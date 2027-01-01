#!/usr/bin/env python3
"""Validate agent plugin sources and build deterministic fofwisdom/claire-agents outputs."""

from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import tomllib
from typing import Any
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE_DIR = REPO_ROOT / "agent_plugins"
DEFAULT_MCP_TOOLS_FILE = REPO_ROOT / "src" / "claire" / "api" / "mcp_tools.py"

FORBIDDEN_EXTENSIONS: frozenset[str] = frozenset({
    ".py",
    ".pyc",
    ".pyo",
    ".sh",
    ".bash",
    ".zsh",
    ".bat",
    ".cmd",
    ".ps1",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
})

ALLOWED_TARGETS: frozenset[str] = frozenset({"antigravity", "claude", "codex", "cursor"})
ALLOWED_SCOPES: frozenset[str] = frozenset({"readonly", "write"})
ALLOWED_SKILL_NAMING: frozenset[str] = frozenset({"single_router", "plugin_colon", "hyphen_prefix"})
ALLOWED_AGENT_NAMING: frozenset[str] = frozenset({"hyphen_prefix", "plugin_colon"})
ALLOWED_HANDOFF_MODES: frozenset[str] = frozenset({"direct_subagent", "forked_internal_skill"})
ALLOWED_GUARD_MODES: frozenset[str] = frozenset({"rules", "claude_pre_tool_use_hook"})
ALLOWED_EXTRACTOR_MCP_MODES: frozenset[str] = frozenset({"per_tool_list", "inherit_mcp"})
REQUIRED_ADAPTER_KEYS: frozenset[str] = frozenset({"skill_naming", "agent_naming", "tool_prefix", "handoff_mode", "guard_mode", "supports_allowed_tools"})
ALLOWED_ADAPTER_KEYS: frozenset[str] = REQUIRED_ADAPTER_KEYS | {"internal_runner_skill", "extractor_mcp_mode"}

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
CLIENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
REVISION_VERSION_RE = re.compile(r"^0\.0\.[1-9]\d*$")
TOOL_PREFIX_RE = re.compile(r"^(?:[a-z][a-z0-9_]*__)?$")
PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z0-9_]+)\}\}")
TOOL_CALL_RE = re.compile(r"(?<![A-Za-z0-9_])((?:mcp__claire__)?[a-z][a-z0-9_]*)\(")
FRONTMATTER_TOOLS_RE = re.compile(r"^(tools|allowed-tools):\s*\[([^\]]+)\]\s*$", re.MULTILINE)
FRONTMATTER_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*):[ \t]*(.*)$")

EXTRACTOR_TOOLS: tuple[str, ...] = ("extract_spec", "extract_queue", "extract_claim", "extract_release", "extract_read", "extract_submit", "kb_list", "entity_search", "graph_neighbors")
INGEST_SKILL_TOOLS: tuple[str, ...] = ("extract_stage", "extract_queue", "kb_list", "doc_list", "adapter_guide", "adapter_submit", "adapter_submission_list", "adapter_submission_get")
REGENERATE_SKILL_TOOLS: tuple[str, ...] = ("extract_stage", "kb_list", "doc_list")
QUERY_SKILL_TOOLS: tuple[str, ...] = ("kb_list", "kb_overview", "layer_list", "bridge_list", "entity_search", "entity_get", "graph_neighbors", "graph_path", "graph_context", "doc_list", "doc_get", "contrib_candidates", "contrib_submit", "agent_list", "case_list", "case_get", "case_create", "case_item_add", "case_synthesis_get", "case_synthesis_submit", "case_events_poll", "case_events_ack", "timeline_permissions", "timeline_read", "timeline_post", "timeline_react", "timeline_media_create", "timeline_digest", "timeline_research")
CLAUDE_FORBIDDEN_FRONTMATTER_KEYS: frozenset[str] = frozenset({"subagent", "mainAgent", "hooks", "mcpServers", "permissionMode", "initialPrompt"})
CLAUDE_HOOKS_PATH = "hooks/hooks.json"
# The built-in tools that the Claude extractor does not get. The guard hook holds the full rule (only the Claire Bible extraction tools); this list keeps the main tools away from the extractor also when hooks do not run.
CLAUDE_EXTRACTOR_DENIED_TOOLS: tuple[str, ...] = ("Bash", "Edit", "Write", "Read", "Glob", "Grep", "NotebookEdit", "WebFetch", "WebSearch", "Agent", "Skill")
CODEX_EXTRACTOR_REFERENCE = "references/extractor.md"
CODEX_SKILL_METADATA = "agents/openai.yaml"
CODEX_SKILL_ICON_SMALL = "assets/icon-small.svg"
CODEX_SKILL_ICON_LARGE = "assets/icon-large.png"
CODEX_PLUGIN_COMPOSER_ICON = "assets/icon.png"
CODEX_PLUGIN_LOGO = "assets/logo.png"
CLAUDE_PLUGIN_ICON = "assets/icon.png"
CLAUDE_ICON_MIN_PX = 512
CLAUDE_ICON_MAX_PX = 2048
CLAUDE_ICON_MAX_BYTES = 2 * 1024 * 1024
BINARY_ASSET_SUFFIXES: frozenset[str] = frozenset({".png"})
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
CLAUDE_SKILL_TOOL_RE = re.compile(r"^Skill\(([a-z0-9][a-z0-9-]*:[a-z0-9][a-z0-9-]*)\)$")

SECRET_OR_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("claire bearer token", re.compile(r"cb_[A-Za-z0-9_-]{8,}")),
    ("github classic token", re.compile(r"ghp_[A-Za-z0-9]{10,}")),
    ("github fine-grained token", re.compile(r"github_pat_[A-Za-z0-9_]{10,}")),
    ("private key header", re.compile(r"BEGIN [A-Z ]*PRIVATE KEY")),
    ("hardcoded production domain", re.compile(r"https://claire\.bible\b")),
    ("legacy self-hosted bundle path", re.compile(r"/clients/[a-z0-9-]+/")),
    ("legacy clients subdomain", re.compile(r"\bclients\.<domain>")),
    ("legacy double-prefixed server id", re.compile(r"claire-antigravity_claire")),
    ("legacy mcp tool name", re.compile(r"\b(?:resolve_entity|kb_candidates|kb_submit|stage_source|list_staged_sources|claim_staged_source|renew_staged_claim|get_extraction_spec|get_staged_source|submit_client_extraction)\b")),
    ("retired extract skill reference", re.compile(r"(?:/claire:extract|\bclaire:extract|\bclaire-extract)(?![a-z0-9_-])")),
)
_LEGACY_CLAUDE_PLUGIN_ID_RE = re.compile(r"\bclaire-claude\b(?!-v\d)")


class BuildValidationError(ValueError):
    """Raised when source validation, schema checks, or security gates fail."""


def _normalize_text(text: str) -> bytes:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require_non_empty_str(data: dict[str, Any], key: str, *, context: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise BuildValidationError(f"{context}: missing or empty string {key!r}")
    return value.strip()


def _validate_source_tree(source_dir: Path) -> None:
    if not source_dir.is_dir():
        raise BuildValidationError(f"source directory does not exist: {source_dir}")
    root = source_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(source_dir, followlinks=False):
        current = Path(dirpath)
        for name in [*dirnames, *filenames]:
            entry = current / name
            st = os.lstat(entry)
            if stat.S_ISLNK(st.st_mode):
                raise BuildValidationError(f"{entry}: symlinks are not allowed in agent_plugins")
            resolved = entry.resolve()
            if not resolved.is_relative_to(root):
                raise BuildValidationError(f"{entry}: path escapes source root")
            if stat.S_ISREG(st.st_mode):
                if st.st_mode & 0o111:
                    raise BuildValidationError(f"{entry}: executable mode bits are not allowed")
                if entry.suffix.lower() in FORBIDDEN_EXTENSIONS:
                    raise BuildValidationError(f"{entry}: forbidden file extension {entry.suffix!r}")


def _load_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise BuildValidationError(f"missing required TOML file: {path}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise BuildValidationError(f"{path}: invalid TOML: {exc}") from exc
    if not isinstance(data, dict):
        raise BuildValidationError(f"{path}: TOML root must be a table")
    return data


def _validate_marketplace_meta(source_dir: Path) -> dict[str, str]:
    meta = _load_toml(source_dir / "marketplace.toml")
    name = _require_non_empty_str(meta, "name", context="marketplace.toml")
    if not ID_RE.fullmatch(name):
        raise BuildValidationError("marketplace.toml: name must match ^[a-z0-9][a-z0-9-]{1,63}$")
    repo = _require_non_empty_str(meta, "repo", context="marketplace.toml")
    if not REPO_RE.fullmatch(repo):
        raise BuildValidationError("marketplace.toml: repo must match owner/repo")
    owner_name = _require_non_empty_str(meta, "owner_name", context="marketplace.toml")
    version = _require_non_empty_str(meta, "version", context="marketplace.toml")
    if not REVISION_VERSION_RE.fullmatch(version):
        raise BuildValidationError("marketplace.toml: version must match revision format 0.0.<n> (n >= 1)")
    description = _require_non_empty_str(meta, "description", context="marketplace.toml")
    return {"name": name, "repo": repo, "owner_name": owner_name, "version": version, "description": description}


def _validate_adapter(raw: dict[str, Any], *, ctx: str) -> dict[str, Any]:
    """Validate declarative [adapter] keys and allowed contract values."""
    adapter_raw = raw.get("adapter")
    if not isinstance(adapter_raw, dict):
        raise BuildValidationError(f"{ctx}: missing required [adapter] table")
    unknown = sorted(set(adapter_raw) - ALLOWED_ADAPTER_KEYS)
    if unknown:
        raise BuildValidationError(f"{ctx}: unknown [adapter] keys {unknown}")
    missing = sorted(REQUIRED_ADAPTER_KEYS - set(adapter_raw))
    if missing:
        raise BuildValidationError(f"{ctx}: missing required [adapter] keys {missing}")

    skill_naming = _require_non_empty_str(adapter_raw, "skill_naming", context=f"{ctx} [adapter]")
    if skill_naming not in ALLOWED_SKILL_NAMING:
        raise BuildValidationError(f"{ctx}: [adapter].skill_naming must be one of {sorted(ALLOWED_SKILL_NAMING)}")
    agent_naming = _require_non_empty_str(adapter_raw, "agent_naming", context=f"{ctx} [adapter]")
    if agent_naming not in ALLOWED_AGENT_NAMING:
        raise BuildValidationError(f"{ctx}: [adapter].agent_naming must be one of {sorted(ALLOWED_AGENT_NAMING)}")

    tool_prefix = adapter_raw.get("tool_prefix")
    if not isinstance(tool_prefix, str) or not TOOL_PREFIX_RE.fullmatch(tool_prefix):
        raise BuildValidationError(f"{ctx}: [adapter].tool_prefix must be empty or match ^[a-z][a-z0-9_]*__$")

    handoff_mode = _require_non_empty_str(adapter_raw, "handoff_mode", context=f"{ctx} [adapter]")
    if handoff_mode not in ALLOWED_HANDOFF_MODES:
        raise BuildValidationError(f"{ctx}: [adapter].handoff_mode must be one of {sorted(ALLOWED_HANDOFF_MODES)}")
    guard_mode = _require_non_empty_str(adapter_raw, "guard_mode", context=f"{ctx} [adapter]")
    if guard_mode not in ALLOWED_GUARD_MODES:
        raise BuildValidationError(f"{ctx}: [adapter].guard_mode must be one of {sorted(ALLOWED_GUARD_MODES)}")

    supports_allowed_tools = adapter_raw.get("supports_allowed_tools")
    if not isinstance(supports_allowed_tools, bool):
        raise BuildValidationError(f"{ctx}: [adapter].supports_allowed_tools must be a boolean")

    internal_runner_skill: str | None = None
    if handoff_mode == "forked_internal_skill":
        internal_runner_skill = _require_non_empty_str(adapter_raw, "internal_runner_skill", context=f"{ctx} [adapter]")
        if not ID_RE.fullmatch(internal_runner_skill):
            raise BuildValidationError(f"{ctx}: [adapter].internal_runner_skill must match ^[a-z0-9][a-z0-9-]{{1,63}}$")
    elif "internal_runner_skill" in adapter_raw:
        raise BuildValidationError(f"{ctx}: [adapter].internal_runner_skill is only valid when handoff_mode == 'forked_internal_skill'")

    extractor_mcp_mode = "per_tool_list"
    if "extractor_mcp_mode" in adapter_raw:
        extractor_mcp_mode = _require_non_empty_str(adapter_raw, "extractor_mcp_mode", context=f"{ctx} [adapter]")
        if extractor_mcp_mode not in ALLOWED_EXTRACTOR_MCP_MODES:
            raise BuildValidationError(f"{ctx}: [adapter].extractor_mcp_mode must be one of {sorted(ALLOWED_EXTRACTOR_MCP_MODES)}")
    if extractor_mcp_mode == "inherit_mcp" and supports_allowed_tools:
        raise BuildValidationError(f"{ctx}: [adapter].extractor_mcp_mode == 'inherit_mcp' is only valid when supports_allowed_tools is false")

    return {
        "skill_naming": skill_naming,
        "agent_naming": agent_naming,
        "tool_prefix": tool_prefix,
        "handoff_mode": handoff_mode,
        "internal_runner_skill": internal_runner_skill,
        "guard_mode": guard_mode,
        "supports_allowed_tools": supports_allowed_tools,
        "extractor_mcp_mode": extractor_mcp_mode,
    }


def _validate_client_meta(client_dir: Path) -> dict[str, Any]:
    raw = _load_toml(client_dir / "client.toml")
    ctx = f"clients/{client_dir.name}/client.toml"
    cid = _require_non_empty_str(raw, "id", context=ctx)
    if not ID_RE.fullmatch(cid):
        raise BuildValidationError(f"{ctx}: id must match ^[a-z0-9][a-z0-9-]{{1,63}}$")
    plugin_name = _require_non_empty_str(raw, "plugin_name", context=ctx)
    if not ID_RE.fullmatch(plugin_name):
        raise BuildValidationError(f"{ctx}: plugin_name must match ^[a-z0-9][a-z0-9-]{{1,63}}$")
    client_id = _require_non_empty_str(raw, "client_id", context=ctx)
    if not CLIENT_ID_RE.fullmatch(client_id):
        raise BuildValidationError(f"{ctx}: client_id must match ^[a-z0-9][a-z0-9-]{{1,31}}$")
    target = _require_non_empty_str(raw, "target", context=ctx)
    if target not in ALLOWED_TARGETS:
        raise BuildValidationError(f"{ctx}: unsupported target {target!r}")
    name = _require_non_empty_str(raw, "name", context=ctx)
    agent_name = _require_non_empty_str(raw, "agent_name", context=ctx)
    version = _require_non_empty_str(raw, "version", context=ctx)
    if not REVISION_VERSION_RE.fullmatch(version):
        raise BuildValidationError(f"{ctx}: version must match revision format 0.0.<n> (n >= 1)")
    license_name = _require_non_empty_str(raw, "license", context=ctx)
    description = _require_non_empty_str(raw, "description", context=ctx)
    scopes_raw = raw.get("required_scopes")
    if not isinstance(scopes_raw, list) or not scopes_raw or not all(isinstance(s, str) and s in ALLOWED_SCOPES for s in scopes_raw):
        raise BuildValidationError(f"{ctx}: required_scopes must be a non-empty list subset of {sorted(ALLOWED_SCOPES)}")
    adapter = _validate_adapter(raw, ctx=ctx)
    display_name: str | None = None
    suggested_prompts: list[str] = []
    if target == "antigravity":
        display_name = _require_non_empty_str(raw, "display_name", context=ctx)
        prompts_raw = raw.get("suggested_prompts")
        if not isinstance(prompts_raw, list) or not (1 <= len(prompts_raw) <= 3) or not all(isinstance(p, str) and p.strip() for p in prompts_raw):
            raise BuildValidationError(f"{ctx}: suggested_prompts must be a list of 1 to 3 non-empty strings")
        suggested_prompts = [p.strip() for p in prompts_raw]
    elif target in ("claude", "codex"):
        raw_display = raw.get("display_name")
        display_name = raw_display.strip() if isinstance(raw_display, str) and raw_display.strip() else name
    return {
        "dir": client_dir,
        "id": cid,
        "plugin_name": plugin_name,
        "client_id": client_id,
        "target": target,
        "name": name,
        "display_name": display_name,
        "agent_name": agent_name,
        "version": version,
        "license": license_name,
        "required_scopes": list(dict.fromkeys(scopes_raw)),
        "description": description,
        "suggested_prompts": suggested_prompts,
        "adapter": adapter,
    }


def _render_template(template_text: str, replacements: dict[str, str]) -> str:
    rendered = template_text
    for key, value in replacements.items():
        rendered = rendered.replace(f"{{{{{key}}}}}", value)
    return rendered


def _check_rendered_content(rel_path: str, text: str) -> None:
    placeholders = PLACEHOLDER_RE.findall(text)
    if rel_path.endswith("mcp_config.json.tmpl"):
        unexpected = [p for p in placeholders if p != "MCP_URL"]
        if unexpected:
            raise BuildValidationError(f"{rel_path}: unexpected template placeholders {unexpected}")
        if "MCP_URL" not in placeholders:
            raise BuildValidationError(f"{rel_path}: missing required {{{{MCP_URL}}}} placeholder")
    elif placeholders:
        raise BuildValidationError(f"{rel_path}: unresolved placeholders {placeholders}")
    for label, pattern in SECRET_OR_FORBIDDEN_PATTERNS:
        if pattern.search(text):
            raise BuildValidationError(f"{rel_path}: forbidden pattern detected ({label})")
    if rel_path != "manifest.json" and _LEGACY_CLAUDE_PLUGIN_ID_RE.search(text):
        raise BuildValidationError(f"{rel_path}: forbidden pattern detected (legacy claude plugin id)")
    if (
        rel_path.startswith("plugins/")
        and any(seg in rel_path for seg in ("/agents/", "/skills/", "/rules/"))
        and rel_path.endswith((".md", ".toml"))
        and "agent-extract-v" in text
    ):
        raise BuildValidationError(f"{rel_path}: hardcoded schema version literal ('agent-extract-v') is forbidden; direct agents to extract_spec")


def _frontmatter(text: str) -> dict[str, str]:
    """Return the top-level keys of the YAML frontmatter of a rendered Markdown file."""
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        return {}
    keys: dict[str, str] = {}
    for line in lines[1:]:
        if line == "---":
            return keys
        match = FRONTMATTER_KEY_RE.match(line)
        if match:
            keys[match.group(1)] = match.group(2).strip()
    raise BuildValidationError("frontmatter has no closing --- line")


def _format_tool_list(tools: tuple[str, ...], tool_prefix: str = "", extra_items: tuple[str, ...] = ()) -> str:
    items = [f"{tool_prefix}{t}" for t in tools] + list(extra_items)
    return "[" + ", ".join(items) + "]"


def _strip_frontmatter(text: str) -> str:
    """Return the Markdown body after any leading YAML frontmatter block."""
    lines = text.split("\n")
    if lines and lines[0] == "---":
        for idx, line in enumerate(lines[1:], start=1):
            if line == "---":
                return "\n".join(lines[idx + 1 :]).lstrip("\n")
    return text


def _demote_markdown_headings(text: str, levels: int = 1) -> str:
    """Demote Markdown ATX headings outside fenced code blocks by `levels`."""
    out: list[str] = []
    in_fence = False
    prefix = "#" * levels
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            out.append(line)
            continue
        if not in_fence and re.match(r"^#{1,5}\s+\S", line):
            out.append(f"{prefix}{line}")
        else:
            out.append(line)
    return "\n".join(out)


def _render_codex_extractor_toml(extractor_agent: str, extractor_md: str) -> bytes:
    """Render the optional Codex custom agent file of the extractor.

    Codex does not apply `sandbox_mode` from a custom agent file (a subagent inherits the parent sandbox).
    The file removes the shell tool with the documented feature key `features.shell_tool`.
    """
    body = _strip_frontmatter(extractor_md).strip()
    if '"""' in body:
        raise BuildValidationError("codex extractor developer_instructions must not contain triple double-quotes")
    description = (
        "Isolated Claire Bible extraction subagent that claims staged sources, "
        "reads nonce-framed content via Claire Bible MCP tools only, and commits validated "
        "extractions to the caller personal knowledge base."
    )
    toml_text = (
        f"name = {json.dumps(extractor_agent)}\n"
        f"description = {json.dumps(description)}\n"
        "features.shell_tool = false\n"
        'developer_instructions = """\n'
        f"{body}\n"
        '"""\n'
    )
    try:
        tomllib.loads(toml_text)
    except tomllib.TOMLDecodeError as exc:
        raise BuildValidationError(f"failed to render valid codex agent TOML: {exc}") from exc
    return _normalize_text(toml_text)


def _render_codex_skill_metadata(display_name: str) -> bytes:
    """Render `agents/openai.yaml` of the Codex skill: the name and the icons that the app shows for the skill."""
    return _normalize_text(
        "interface:\n"
        f"  display_name: {json.dumps(display_name, ensure_ascii=False)}\n"
        f"  icon_small: {json.dumps('./' + CODEX_SKILL_ICON_SMALL)}\n"
        f"  icon_large: {json.dumps('./' + CODEX_SKILL_ICON_LARGE)}\n"
    )


def _codex_skill_notes(extractor_ref: str) -> str:
    """Return the Codex sections of the router skill: the connection check and the extractor handoff.

    A Codex plugin holds skills only. It cannot hold the MCP server address of one user, a custom agent, or AGENTS.md rules.
    Thus the skill must work with the plugin only: it tells the user how to add the `claire` server, and it starts the extractor from a reference file.
    """
    return (
        "\n\n## Connection Check (do this first)\n\n"
        "This plugin holds the skill only. The Claire Bible tools come from an MCP server with the name `claire`, which the user adds to Codex one time.\n\n"
        "If the Claire Bible MCP tools (for example `kb_list` and `extract_stage`) are not available in this session, do not start a subcommand. Do only these steps:\n\n"
        "1. Do not download archives, do not install files, and do not edit `~/.codex` or other local files by hand. Do not open Claire Bible web pages to look for a login.\n"
        "2. If the user did not give the address of their Claire Bible server, ask for it. The MCP endpoint URL is that address with `/mcp` at the end (for example `https://claire.example.org/mcp`). Do not give `/account/mcp` as the connection URL; that console page is only for copying the exact URL and managing OAuth grants.\n"
        "3. Tell the user to do these steps, and put the MCP URL of the user in the text:\n"
        "   1. Open **Settings**, then select **MCP servers**.\n"
        "   2. Select **Add server**. Enter the name `claire`, choose **Streamable HTTP**, and enter the MCP URL.\n"
        "   3. Save the server, then select **Restart**.\n"
        "   4. Select **Authenticate** for `claire`. The browser opens the Claire Bible sign-in page. Sign in and approve the `readonly` and `write` scopes.\n"
        "   5. Start a new chat and give the request again.\n"
        "4. Tell the user that a terminal gives the same result: `codex mcp add claire --url \"<MCP URL>\"`, then `codex mcp login claire`. Run these two commands yourself only when the user tells you to run them.\n\n"
        "If the tools are available but a call returns an authorization error, tell the user to select **Authenticate** for `claire` in **Settings** -> **MCP servers** (or to run `codex mcp login claire`).\n\n"
        f"## Handoff to `{extractor_ref}`\n\n"
        f"In this skill, \"invoke `{extractor_ref}`\" has this meaning:\n\n"
        f"1. If a custom agent with the name `{extractor_ref}` is available in this session, spawn that agent.\n"
        f"2. If not, read `{CODEX_EXTRACTOR_REFERENCE}` in the folder of this skill, spawn one subagent (the built-in `default` agent), and give it the full text of that file as its instructions.\n\n"
        "In the two cases, the handoff prompt holds only `document_id`, `kb=\"personal\"`, the re-extraction or rendition instruction of the subcommand, and the model name (see below). "
        "Do not set a model for the subagent: it inherits the model of the parent session. Wait for the subagent, then report its summary. "
        "If you cannot spawn a subagent, stop and tell the user. The top-level agent never calls `extract_read`.\n\n"
        "Model name in the handoff prompt (the subagent copies it to `payload.model`):\n\n"
        "1. Give the name of your active model as your runtime or session context states it. If the context states the exact model ID, give that ID.\n"
        "2. If the context states only a less exact name (a display name or a model family), give that name as the context states it. A less exact name is better than no name.\n"
        "3. Do not take a model name from memory, do not guess a version, and do not copy a model name from these instructions.\n"
        "4. If the context states no model name, give none. Claire Bible then shows the name of the agent plugin for the document. Do not report this as an error."
    )


def claude_guard_hooks(extractor_ref: str, *, ingest_command: str = "/claire:ingest") -> bytes:
    """Return the one fixed hooks file of the Claude bundle (owner decision CD1).

    The two PreToolUse guards do not use the name of the MCP server: the user (or the client) gives that name.

    1. ``extract_read`` runs only in the isolated extractor subagent.
    2. The extractor subagent runs only the Claire Bible extraction tools (``EXTRACTOR_TOOLS``, on a server of any name) and ``ToolSearch``, which loads their schemas.

    The model writes the arguments of a call (``tool_input``), so a key ``agent_type`` or ``tool_name`` there must not open a guard. Each permission thus reads only the part of the hook input before ``"tool_input"``, where Claude Code puts the two keys. The second guard looks for ``agent_type`` in the full input, because a match there only adds the limit. If Claude Code changes the key order, the guards refuse calls; they do not permit more. The guards also fail closed when ``tr``, ``sed``, or ``grep`` is not available.
    """
    head = "sed 's/\"tool_input\".*//'"
    is_extractor = f"grep -Eq '\"agent_type\" *: *\"{extractor_ref}\"'"
    read_message = f"Claire Bible: extract_read is allowed only in the {extractor_ref} subagent. Use {ingest_command}, or give the document_id to {extractor_ref}."
    read_command = f"i=$(tr -d '\\n') && printf '%s\\n' \"$i\" | {head} | {is_extractor} && exit 0; echo '{read_message}' >&2; exit 2"
    tools_message = f"Claire Bible: the {extractor_ref} subagent can use only the Claire Bible extraction tools."
    allowed_tool = f"grep -Eq '\"tool_name\" *: *\"(ToolSearch|mcp__[^\"]+__({'|'.join(EXTRACTOR_TOOLS)}))\"'"
    tools_command = f"m='{tools_message}'; i=$(tr -d '\\n') && {{ printf '%s\\n' \"$i\" | {is_extractor}; case $? in 0) printf '%s\\n' \"$i\" | {head} | {allowed_tool} && exit 0 ;; 1) exit 0 ;; esac; }}; echo \"$m\" >&2; exit 2"
    doc = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "^mcp__.*__extract_read$", "hooks": [{"type": "command", "command": read_command}]},
                {"matcher": ".*", "hooks": [{"type": "command", "command": tools_command}]},
            ]
        }
    }
    return _json_bytes(doc)


def _claude_server_note(extractor_ref: str, *, probe_tool: str, access: str, hands_off: bool) -> str:
    """The connection section of a Claude skill: the Claire Bible server can have any name, so the skill finds it by its tools."""
    lines = [
        "\n\n## Claire Bible Server (do this first)\n\n"
        "The Claire Bible tools come from the MCP server that the user connected. The name of that server is not fixed: each tool has the name `mcp__<server>__<tool>` (for example `mcp__claire__kb_list`). "
        f"In this skill, a tool name without a prefix (`kb_list`, `{probe_tool}`) is the tool with that name on the Claire Bible server.\n\n"
        f"1. Find each connected MCP server that has both `kb_list` and `{probe_tool}`. Search the deferred tools too. Do not use the server name to decide.\n"
        "2. If there is no such server, stop and change nothing on the server. Tell the user the MCP endpoint URL pattern directly: `https://<your-claire-bible-server>/mcp` (for example `https://claire.example.org/mcp`), and do not give `/account/mcp` as the connection URL. Give the matching setup option:\n"
        "   - **Claude Code / Desktop Code mode (full ingest, regenerate, and query)**: run `claude mcp add --transport http --scope user claire \"https://<your-claire-bible-server>/mcp\"` and then `claude mcp login claire` (sign in and approve `readonly` and `write`). If the user wants a copyable prompt, mention that the Claire Bible MCP console page (`/account/mcp`) shows the exact server URL, quick setup prompt, and OAuth grants.\n"
        "   - **Claude Desktop general chat / claude.ai web (read-only search only)**: add `https://<your-claire-bible-server>/mcp` as a custom connector under **Plugins** (`플러그인`) in the Claude desktop app (or **Connectors** / `커넥터` settings on web or older builds), and clear **Allow write access** on the consent screen.\n"
        "   Then ask the user to sign in and give the request again.\n"
        "3. If there is more than one such server, ask the user which server to use, by its name. Use only that server for the full request.\n"
        f"4. Call `kb_list` on the server. If the call fails because of sign-in or scope, stop and tell the user to sign in to the server again with {access} access.",
    ]
    if hands_off:
        lines.append(f"\n5. Give the server name to `{extractor_ref}` together with the `document_id` (`server=<server name>`).")
    return "".join(lines)


def _check_bundle_conformance(
    plugin_rel_root: str,
    plugin_name: str,
    bundle_files: dict[str, bytes],
    adapter: dict[str, Any],
    extractor_ref: str,
    ingest_skill: str,
    query_skill: str,
    regenerate_skill: str | None = None,
) -> None:
    """Validate bundle guard mode, skill inventory, frontmatter keys, and forked runner rules."""
    guard_mode = adapter["guard_mode"]
    if guard_mode == "claude_pre_tool_use_hook":
        hook_paths = sorted(p for p in bundle_files if p.startswith("hooks/"))
        ingest_command = f"/{plugin_name}:{ingest_skill}" if adapter["skill_naming"] == "plugin_colon" else ingest_skill
        if hook_paths != [CLAUDE_HOOKS_PATH] or bundle_files[CLAUDE_HOOKS_PATH] != claude_guard_hooks(extractor_ref, ingest_command=ingest_command):
            raise BuildValidationError(f"{plugin_rel_root}: {CLAUDE_HOOKS_PATH} must be equal to the fixed guard and no other hook file is allowed")
    elif guard_mode == "rules":
        if any(p.startswith("hooks/") for p in bundle_files):
            raise BuildValidationError(f"{plugin_rel_root}: hook files are not allowed when guard_mode == 'rules'")
        if "rules/AGENTS.md" not in bundle_files:
            raise BuildValidationError(f"{plugin_rel_root}: missing rules/AGENTS.md for guard_mode == 'rules'")

    if adapter["skill_naming"] == "single_router":
        user_skills = {plugin_name}
    else:
        user_skills = {ingest_skill, query_skill}
        if regenerate_skill:
            user_skills.add(regenerate_skill)
    expected_skills = set(user_skills)
    runner_skill = adapter.get("internal_runner_skill")
    if adapter["handoff_mode"] == "forked_internal_skill" and runner_skill:
        expected_skills.add(runner_skill)

    codex_extractor_reference = f"skills/{plugin_name}/{CODEX_EXTRACTOR_REFERENCE}" if ".codex-plugin/plugin.json" in bundle_files else None
    skill_files = sorted(p for p in bundle_files if p.startswith("skills/"))
    actual_skills: set[str] = set()
    codex_skill_extras = {f"skills/{plugin_name}/{rel}" for rel in (CODEX_EXTRACTOR_REFERENCE, CODEX_SKILL_METADATA, CODEX_SKILL_ICON_SMALL, CODEX_SKILL_ICON_LARGE)} if codex_extractor_reference else set()
    for rel_skill in skill_files:
        if rel_skill in codex_skill_extras:
            continue
        parts = Path(rel_skill).parts
        if len(parts) != 3 or parts[2] != "SKILL.md":
            raise BuildValidationError(f"{plugin_rel_root}/{rel_skill}: unexpected file in skills directory")
        actual_skills.add(parts[1])
    if actual_skills != expected_skills:
        raise BuildValidationError(f"{plugin_rel_root}: bundle skills {sorted(actual_skills)} must exactly match {sorted(expected_skills)}")

    agent_refs = {
        f"{plugin_name}:{Path(p).stem}" if adapter["agent_naming"] == "plugin_colon" else Path(p).stem
        for p in bundle_files
        if p.startswith("agents/") and p.endswith(".md")
    }
    skill_refs = {
        f"{plugin_name}:{Path(p).parent.name}" if adapter["skill_naming"] == "plugin_colon" else Path(p).parent.name
        for p in bundle_files
        if p.startswith("skills/") and p.endswith("/SKILL.md")
    }

    supports_allowed_tools = adapter["supports_allowed_tools"]
    for rel_file, data in sorted(bundle_files.items()):
        if not rel_file.endswith(".md") or not (rel_file.startswith("agents/") or rel_file.startswith("skills/")):
            continue
        if rel_file == codex_extractor_reference:
            continue
        repo_rel = f"{plugin_rel_root}/{rel_file}"
        try:
            keys = _frontmatter(data.decode("utf-8"))
        except BuildValidationError as exc:
            raise BuildValidationError(f"{repo_rel}: {exc}") from exc

        if supports_allowed_tools:
            forbidden = sorted(CLAUDE_FORBIDDEN_FRONTMATTER_KEYS & set(keys))
            if forbidden:
                raise BuildValidationError(f"{repo_rel}: frontmatter keys {forbidden} are not allowed when supports_allowed_tools is true")
            if rel_file.startswith("agents/") and ("tools" in keys or keys.get("disallowedTools") != _format_tool_list(CLAUDE_EXTRACTOR_DENIED_TOOLS)):
                raise BuildValidationError(f"{repo_rel}: agent must declare the fixed disallowedTools list and no tools list (a tools entry needs the name of the MCP server)")
            for fm_match in FRONTMATTER_TOOLS_RE.finditer(data.decode("utf-8")):
                for item in (i.strip() for i in fm_match.group(2).split(",")):
                    skill_match = CLAUDE_SKILL_TOOL_RE.fullmatch(item)
                    if skill_match and skill_match.group(1) not in skill_refs:
                        raise BuildValidationError(f"{repo_rel}: {item!r} is not a skill of this bundle")
        elif "allowed-tools" in keys:
            raise BuildValidationError(f"{repo_rel}: allowed-tools is not supported when supports_allowed_tools is false")

        if rel_file.startswith("skills/"):
            skill_dir_name = Path(rel_file).parent.name
            is_forked = keys.get("context") == "fork"
            agent_ref = keys.get("agent")
            if is_forked:
                if keys.get("user-invocable") != "false":
                    raise BuildValidationError(f"{repo_rel}: skill with context: fork must set user-invocable: false")
                if agent_ref != extractor_ref:
                    if agent_ref not in agent_refs:
                        raise BuildValidationError(f"{repo_rel}: agent {agent_ref!r} is not an agent of this bundle")
                    raise BuildValidationError(f"{repo_rel}: skill with context: fork must set agent: {extractor_ref}")
            elif agent_ref is not None:
                if agent_ref not in agent_refs:
                    raise BuildValidationError(f"{repo_rel}: agent {agent_ref!r} is not an agent of this bundle")
                raise BuildValidationError(f"{repo_rel}: agent requires context: fork")

            if adapter["handoff_mode"] == "forked_internal_skill" and skill_dir_name == runner_skill:
                if not is_forked:
                    raise BuildValidationError(f"{repo_rel}: internal runner skill must set context: fork")
            elif skill_dir_name in user_skills:
                if is_forked or keys.get("user-invocable") == "false":
                    raise BuildValidationError(f"{repo_rel}: user-facing skill must not set context: fork or user-invocable: false")

    if ".claude-plugin/plugin.json" in bundle_files:
        try:
            claude_manifest = json.loads(bundle_files[".claude-plugin/plugin.json"].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BuildValidationError(f"{plugin_rel_root}/.claude-plugin/plugin.json: invalid JSON: {exc}") from exc
        if not isinstance(claude_manifest, dict) or not str(claude_manifest.get("displayName") or "").strip():
            raise BuildValidationError(f"{plugin_rel_root}/.claude-plugin/plugin.json: displayName must not be empty")
        if claude_manifest.get("icon") != f"./{CLAUDE_PLUGIN_ICON}":
            raise BuildValidationError(f"{plugin_rel_root}/.claude-plugin/plugin.json: icon must be './{CLAUDE_PLUGIN_ICON}'")
        if CLAUDE_PLUGIN_ICON not in bundle_files:
            raise BuildValidationError(f"{plugin_rel_root}: missing {CLAUDE_PLUGIN_ICON}")
        icon_bytes = bundle_files[CLAUDE_PLUGIN_ICON]
        if not icon_bytes.startswith(PNG_SIGNATURE) or len(icon_bytes) < 24 or icon_bytes[12:16] != b"IHDR":
            raise BuildValidationError(f"{plugin_rel_root}/{CLAUDE_PLUGIN_ICON}: must be a valid PNG file with an IHDR header")
        if len(icon_bytes) > CLAUDE_ICON_MAX_BYTES:
            raise BuildValidationError(f"{plugin_rel_root}/{CLAUDE_PLUGIN_ICON}: icon size {len(icon_bytes)} exceeds maximum {CLAUDE_ICON_MAX_BYTES} bytes")
        width = int.from_bytes(icon_bytes[16:20], "big")
        height = int.from_bytes(icon_bytes[20:24], "big")
        if width != height or not (CLAUDE_ICON_MIN_PX <= width <= CLAUDE_ICON_MAX_PX):
            raise BuildValidationError(f"{plugin_rel_root}/{CLAUDE_PLUGIN_ICON}: icon must be a square PNG between {CLAUDE_ICON_MIN_PX}x{CLAUDE_ICON_MIN_PX} and {CLAUDE_ICON_MAX_PX}x{CLAUDE_ICON_MAX_PX} px (got {width}x{height})")

    if ".codex-plugin/plugin.json" in bundle_files:
        try:
            codex_manifest = json.loads(bundle_files[".codex-plugin/plugin.json"].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BuildValidationError(f"{plugin_rel_root}/.codex-plugin/plugin.json: invalid JSON: {exc}") from exc
        if codex_manifest.get("skills") != "./skills/":
            raise BuildValidationError(f"{plugin_rel_root}/.codex-plugin/plugin.json: skills must be './skills/'")
        if "mcpServers" in codex_manifest:
            raise BuildValidationError(f"{plugin_rel_root}/.codex-plugin/plugin.json: must not embed mcpServers (Option A)")
        codex_agent_rel = f"agents/{extractor_ref}.toml"
        if codex_agent_rel not in bundle_files:
            raise BuildValidationError(f"{plugin_rel_root}: missing {codex_agent_rel}")
        try:
            agent_cfg = tomllib.loads(bundle_files[codex_agent_rel].decode("utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise BuildValidationError(f"{plugin_rel_root}/{codex_agent_rel}: invalid TOML: {exc}") from exc
        if agent_cfg.get("name") != extractor_ref:
            raise BuildValidationError(f"{plugin_rel_root}/{codex_agent_rel}: name must equal {extractor_ref!r}")
        if "sandbox_mode" in agent_cfg:
            raise BuildValidationError(f"{plugin_rel_root}/{codex_agent_rel}: sandbox_mode has no effect in a custom agent file and must not be set")
        if agent_cfg.get("features") != {"shell_tool": False}:
            raise BuildValidationError(f"{plugin_rel_root}/{codex_agent_rel}: features must be exactly shell_tool = false")
        developer_instructions = str(agent_cfg.get("developer_instructions") or "").strip()
        if not developer_instructions:
            raise BuildValidationError(f"{plugin_rel_root}/{codex_agent_rel}: developer_instructions must not be empty")
        if codex_extractor_reference is None or codex_extractor_reference not in bundle_files:
            raise BuildValidationError(f"{plugin_rel_root}: missing skills/{plugin_name}/{CODEX_EXTRACTOR_REFERENCE}")
        if bundle_files[codex_extractor_reference].decode("utf-8").strip() != developer_instructions:
            raise BuildValidationError(f"{plugin_rel_root}/{codex_extractor_reference}: must be equal to the developer_instructions of {codex_agent_rel}")
        interface = codex_manifest.get("interface")
        if not isinstance(interface, dict) or not str(interface.get("displayName") or "").strip():
            raise BuildValidationError(f"{plugin_rel_root}/.codex-plugin/plugin.json: interface.displayName must not be empty")
        if interface.get("composerIcon") != f"./{CODEX_PLUGIN_COMPOSER_ICON}" or interface.get("logo") != f"./{CODEX_PLUGIN_LOGO}":
            raise BuildValidationError(f"{plugin_rel_root}/.codex-plugin/plugin.json: interface.composerIcon and interface.logo must be './{CODEX_PLUGIN_COMPOSER_ICON}' and './{CODEX_PLUGIN_LOGO}'")
        for required_asset in (CODEX_PLUGIN_COMPOSER_ICON, CODEX_PLUGIN_LOGO, *sorted(codex_skill_extras)):
            if required_asset not in bundle_files:
                raise BuildValidationError(f"{plugin_rel_root}: missing {required_asset}")
        if bundle_files[f"skills/{plugin_name}/{CODEX_SKILL_METADATA}"] != _render_codex_skill_metadata(interface["displayName"]):
            raise BuildValidationError(f"{plugin_rel_root}/skills/{plugin_name}/{CODEX_SKILL_METADATA}: must be equal to the generated skill metadata")
        skill_text = bundle_files[f"skills/{plugin_name}/SKILL.md"].decode("utf-8")
        for required in ("## Connection Check", CODEX_EXTRACTOR_REFERENCE, "**MCP servers**", "**Add server**", "**Authenticate**"):
            if required not in skill_text:
                raise BuildValidationError(f"{plugin_rel_root}/skills/{plugin_name}/SKILL.md: missing {required!r}")


def _extract_mcp_tool_names(mcp_tools_file: Path) -> set[str]:
    source = mcp_tools_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(mcp_tools_file))
    tools: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "build_mcp_app":
            for inner in ast.walk(node):
                if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for dec in inner.decorator_list:
                        if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute):
                            if isinstance(dec.func.value, ast.Name) and dec.func.value.id == "mcp" and dec.func.attr == "tool":
                                tools.add(inner.name)
    if not tools:
        raise BuildValidationError(f"{mcp_tools_file}: failed to extract any @mcp.tool definitions")
    return tools


def _verify_mcp_contracts(
    rendered_files: dict[str, bytes],
    mcp_tools_file: Path,
    bundle_adapters: dict[str, tuple[dict[str, Any], str, str]],
) -> None:
    if not mcp_tools_file.is_file():
        return
    server_tools = _extract_mcp_tool_names(mcp_tools_file)
    for rel_path, raw in rendered_files.items():
        if not rel_path.endswith(".md"):
            continue
        text = raw.decode("utf-8")
        bundle_info = next((info for prefix, info in bundle_adapters.items() if rel_path.startswith(prefix)), None)
        if bundle_info is not None:
            adapter, extractor_ref, extractor_path = bundle_info
            tool_prefix = adapter["tool_prefix"]
            supports_allowed_tools = adapter["supports_allowed_tools"]
            extractor_mcp_mode = adapter.get("extractor_mcp_mode", "per_tool_list")
            fm_keys = _frontmatter(text)
            forked_extractor_skill = fm_keys.get("context") == "fork" and fm_keys.get("agent") == extractor_ref
            is_extractor_file = rel_path.endswith(f"/{extractor_path}")
        else:
            tool_prefix = ""
            supports_allowed_tools = False
            extractor_mcp_mode = "per_tool_list"
            fm_keys = {}
            forked_extractor_skill = False
            is_extractor_file = Path(rel_path).name in ("extractor.md", "claire-extractor.md")

        for fm_match in FRONTMATTER_TOOLS_RE.finditer(text):
            fm_key = fm_match.group(1)
            if fm_key == "allowed-tools" and not supports_allowed_tools:
                raise BuildValidationError(f"{rel_path}: allowed-tools is not allowed when supports_allowed_tools is false")
            declared = [item.strip() for item in fm_match.group(2).split(",") if item.strip()]
            if extractor_mcp_mode == "inherit_mcp" and is_extractor_file and fm_key == "tools":
                if declared != ["send_message"]:
                    raise BuildValidationError(f"{rel_path}: extractor tools must be [send_message] when extractor_mcp_mode == 'inherit_mcp'")
                if fm_keys.get("inheritMcp") != "true":
                    raise BuildValidationError(f"{rel_path}: extractor must set inheritMcp: true when extractor_mcp_mode == 'inherit_mcp'")
                continue
            normalized_declared: list[str] = []
            for item in declared:
                if supports_allowed_tools and fm_key == "allowed-tools" and CLAUDE_SKILL_TOOL_RE.fullmatch(item):
                    continue
                if tool_prefix:
                    if not item.startswith(tool_prefix):
                        raise BuildValidationError(f"{rel_path}: frontmatter tool {item!r} must use {tool_prefix} prefix")
                    normalized_declared.append(item.removeprefix(tool_prefix))
                else:
                    if item.startswith("mcp__"):
                        raise BuildValidationError(f"{rel_path}: frontmatter tool {item!r} must not use mcp__ prefix")
                    normalized_declared.append(item)
            missing = [name for name in normalized_declared if name not in server_tools]
            if missing:
                raise BuildValidationError(f"{rel_path}: frontmatter declares unknown MCP tools: {missing}")
            if "extract_read" in normalized_declared and not is_extractor_file and not (fm_key == "allowed-tools" and forked_extractor_skill):
                raise BuildValidationError(f"{rel_path}: non-extractor file must not declare extract_read")
        if Path(rel_path).name in ("extractor.md", "claire-extractor.md", "SKILL.md", "AGENTS.md"):
            for match in TOOL_CALL_RE.finditer(text):
                raw_name = match.group(1)
                if extractor_mcp_mode == "inherit_mcp" and raw_name == "call_mcp_tool":
                    continue
                bare_name = raw_name.removeprefix("mcp__claire__") if raw_name.startswith("mcp__claire__") else raw_name
                if bare_name not in server_tools:
                    raise BuildValidationError(f"{rel_path}: calls unknown MCP tool {raw_name!r}")


def _render_top_readme(market: dict[str, str], clients: list[dict[str, Any]]) -> str:
    repo = market["repo"]
    version = market["version"]
    ag_client = next((c for c in clients if c["target"] == "antigravity"), clients[0])
    ag_ver = ag_client["version"]
    ag_pkg = f"{ag_client['id']}-v{ag_ver}"
    codex_client = next((c for c in clients if c["target"] == "codex"), None)
    codex_pkg = f"{codex_client['id']}-v{codex_client['version']}" if codex_client else f"claire-codex-v{version}"
    lines = [
        f"# {market['name']}",
        "",
        f"> Automated mirror generated from [fofwisdom/claire-bible](https://github.com/fofwisdom/claire-bible) (`agent_plugins/`). Do not edit files in this repository manually; submit changes to `fofwisdom/claire-bible`.",
        "",
        "[Antigravity GUI 가이드 (KO)](./docs/antigravity.ko.md) · [Antigravity GUI Guide (EN)](./docs/antigravity.en.md) · [Claude 가이드 (KO)](./docs/claude.ko.md) · [Claude Guide (EN)](./docs/claude.en.md) · [ChatGPT (Codex) 가이드 (KO)](./docs/chatgpt.ko.md) · [ChatGPT (Codex) Guide (EN)](./docs/chatgpt.en.md)",
        "",
        market["description"],
        "",
        "## Architecture: Standalone `claire` Server + `claire` Plugin",
        "",
        "- Register your remote Claire Bible `/mcp` endpoint once as a standalone OAuth 2.1 MCP server so Antigravity exposes `claire/<tool>` and Codex reads `mcp_servers.claire` without double prefixes. Claude discovers the Claire Bible server by its tools and works with any server name (the setup prompt uses `claire` for permission pre-approval).",
        "- Install the **`claire`** plugin for your client to expose the unified `claire` + subcommand workflow (`claire ingest` / `claire regenerate` / `claire query` on Antigravity; `$claire ingest` / `$claire regenerate` / `$claire query` on Codex; `/claire:ingest` / `/claire:regenerate` / `/claire:query` on Claude) plus isolated extraction (`claire-extractor` / `claire:extractor`). Upgrading the plugin never overwrites your global server URL.",
        "",
        "## Supported Agents",
        "",
    ]
    for client in clients:
        lines.append(f"- **`{client['plugin_name']}`** (`{client['target']}`, `{client['id']}-v{client['version']}`): {client['description']}")
    lines.extend([
        "",
        '<a id="antigravity"></a>',
        "## Antigravity (GUI-First Setup)",
        "",
        "- **Step-by-step guides**: [한국어 가이드](./docs/antigravity.ko.md) · [English Guide](./docs/antigravity.en.md)",
        f"- **GitHub Releases**: [Download `{ag_pkg}.zip`](https://github.com/{repo}/releases/latest)",
        "",
        "1. Merge `mcpServers.claire` pointing to `https://<your-claire-bible-server>/mcp` into `~/.gemini/config/mcp_config.json` and install the plugin under `~/.gemini/config/plugins/claire` (you can copy the **Antigravity quick setup prompt** or download `mcp_config.json` from the Claire Bible MCP console page `/account/mcp` and paste the prompt into Antigravity `+ New Conversation`).",
        "2. Open **`Customizations -> Installed -> MCP Servers`**, click **`Authenticate`** next to **`claire`**, approve `readonly` and `write` in the browser, copy the authorization code, paste it into **`Enter authorization code`**, and click **`Submit`**.",
        "3. On first run when `Allow using this MCP tool?` (`claire/<tool>`) prompts, pick **`3 Yes, and always allow`** -> **`Submit`**.",
        "4. Use the unified `claire` skill (`claire ingest`, `claire regenerate`, `claire query`) or pick one of the 3 starter suggested prompts (extraction mode is chosen per ingest request, so no global mode switch is needed).",
        "",
        '<a id="claude"></a>',
        "## Claude (Desktop App Code Mode and Claude Code)",
        "",
        "- **Step-by-step guides**: [한국어 안내](./docs/claude.ko.md) · [English Guide](./docs/claude.en.md)",
        "",
        f"1. In the Claude desktop app (Code mode), open **Plugins -> Add -> Add marketplace**, enter **`{repo}`**, click **Sync**, and click **Add to this computer** next to **`claire`**.",
        "2. Connect your Claire Bible MCP endpoint URL (`https://<your-claire-bible-server>/mcp`) as the user-scope server **`claire`** via `claude mcp add --transport http --scope user claire \"https://<your-claire-bible-server>/mcp\"` and `claude mcp login claire` (approving `readonly` and `write`). As a helper, the Claire Bible MCP console page (`/account/mcp`) provides the copyable **Claude quick setup prompt**, exact URL, and OAuth grant management. For read-only chat in the Claude desktop app, add the same `/mcp` URL as a custom connector under **Plugins** (or **Connectors** on claude.ai web / older builds).",
        "3. Start Claude again and use `/claire:ingest` (stages URLs, files, or notes and drains pending items via the isolated extractor), `/claire:regenerate` (re-extracts from stored raw text), and `/claire:query` (searches your knowledge graph).",
        "",
        '<a id="chatgpt"></a>',
        "## ChatGPT (Codex App, Codex CLI, and ChatGPT Web/Desktop)",
        "",
        "- **Step-by-step guides**: [한국어 안내](./docs/chatgpt.ko.md) · [English Guide](./docs/chatgpt.en.md)",
        "",
        f"1. **Codex app / CLI: install the plugin**: Add the marketplace **`{repo}`** in the plugin page of the Codex app (CLI: `codex plugin marketplace add {repo}`) and install **`Claire Bible`** (`claire`). The plugin holds the unified `claire` skill (`$claire ingest` / `$claire regenerate` / `$claire query`). No file download is necessary.",
        "2. **Codex app / CLI: connect your Claire Bible server**: Open **Settings -> MCP servers -> Add server**, enter the name `claire`, choose **Streamable HTTP**, and enter your MCP endpoint URL (`https://<your-claire-bible-server>/mcp`; you can also copy it and manage OAuth grants on `/account/mcp`). Save, select **Restart**, then select **Authenticate** and approve `readonly` and `write` in the browser. In a terminal, `codex mcp add claire --url ...` -> `codex mcp login claire` gives the same result. If the server is not connected, `$claire` gives these steps in the chat.",
        "3. **ChatGPT web / desktop chat (read-only search)**: Enable **Developer Mode** in ChatGPT connector settings, add `https://<your-claire-bible-server>/mcp` with OAuth, and **clear `Allow write access`** on the Claire Bible consent screen so only `readonly` is granted.",
        "",
        "<details>",
        "<summary>CLI &amp; Advanced Verification (Terminal / SHA256SUMS)</summary>",
        "",
        f"- Claude Code CLI: `claude plugin install claire --marketplace {repo}` -> `claude mcp add --transport http --scope user claire https://<your-claire-bible-server>/mcp` -> `claude mcp login claire`.",
        f"- Codex CLI: `codex plugin marketplace add {repo}` -> install `claire` -> `codex mcp add claire --url \"https://<your-claire-bible-server>/mcp\"` -> `codex mcp login claire`. Optional hardening: `{codex_pkg}.tar.gz` from [GitHub Releases](https://github.com/{repo}/releases/latest) holds `agents/claire-extractor.toml` (an extractor agent without the shell tool) and `rules/AGENTS.md`; see the ChatGPT guide.",
        f"- Antigravity CLI / checksum check: download `{ag_pkg}.tar.gz` and `SHA256SUMS` from [GitHub Releases](https://github.com/{repo}/releases/latest), run `sha256sum -c SHA256SUMS --ignore-missing`, extract into `~/.gemini/config/plugins/`, and add `mcpServers.claire` in `~/.gemini/config/mcp_config.json`.",
        "",
        "</details>",
        "",
        "## Server Authentication Model",
        "",
        f"This repository (`v{version}`) distributes static client skills, subagents, rules, and templates only. Zero server tokens or secrets are included. Every Claire Bible instance shares these bundles and authenticates dynamically over OAuth 2.1 (`PKCE S256` or `/device`).",
        "",
    ])
    return "\n".join(lines)


def render_release_notes(market: dict[str, str], clients: list[dict[str, Any]]) -> bytes:
    repo = market["repo"]
    version = market["version"]
    ag_client = next((c for c in clients if c["target"] == "antigravity"), clients[0])
    ag_version = ag_client["version"]
    ag_asset = f"{ag_client['id']}-v{ag_version}.zip"
    ag_tar = f"{ag_client['id']}-v{ag_version}.tar.gz"
    codex_client = next((c for c in clients if c["target"] == "codex"), None)
    codex_version = codex_client["version"] if codex_client else version
    codex_id = codex_client["id"] if codex_client else "claire-codex"
    codex_asset = f"{codex_id}-v{codex_version}.zip"
    codex_tar = f"{codex_id}-v{codex_version}.tar.gz"
    lines = [
        f"# Claire Bible Agent Plugins v{version}",
        "",
        f"[한국어 상세 가이드 (Antigravity)](https://github.com/{repo}/blob/main/docs/antigravity.ko.md) · [English Setup Guide (Antigravity)](https://github.com/{repo}/blob/main/docs/antigravity.en.md) · [Claude 가이드 (KO)](https://github.com/{repo}/blob/main/docs/claude.ko.md) · [Claude Guide (EN)](https://github.com/{repo}/blob/main/docs/claude.en.md) · [ChatGPT (Codex) 가이드 (KO)](https://github.com/{repo}/blob/main/docs/chatgpt.ko.md) · [ChatGPT (Codex) Guide (EN)](https://github.com/{repo}/blob/main/docs/chatgpt.en.md)",
        "",
        "## Included Unified Subcommand UX (`ingest` / `regenerate` / `query`)",
        "",
        "- **Antigravity**: Unified `claire` skill (`claire ingest`, `claire regenerate`, `claire query`), 3 starter suggested prompts, and the isolated `claire-extractor` subagent.",
        "- **Claude**: 3 subcommand skills (`/claire:ingest`, `/claire:regenerate`, `/claire:query`), hidden forked runner (`extract-runner`), isolated `claire:extractor` subagent (`disallowedTools` for built-in tools), server discovery by tools (works with an MCP server of any name), and two fail-closed `PreToolUse` guard hooks (`extract_read` isolation + extractor tool allow list).",
        "- **ChatGPT (Codex + Web/Desktop)**: Unified `claire` skill (`$claire ingest`, `$claire regenerate`, `$claire query`), extractor subagent started from the skill (`skills/claire/references/extractor.md`), optional `agents/claire-extractor.toml` without the shell tool, `.codex-plugin/plugin.json`, `.agents/plugins/marketplace.json`, and read-only (`readonly`) custom connector guide for ChatGPT web/desktop.",
        "",
        "## Which file do I need? / 어떤 파일을 내려받으면 되나요?",
        "",
        "| Client / 앱 | Recommended Action / 권장 방법 | Asset / 내려받을 파일 |",
        "| :--- | :--- | :--- |",
        f"| **Antigravity (GUI)** | `https://<내-Claire-Bible-서버-주소>/mcp` 주소를 `mcp_config.json`에 병합하고 아래 `.zip`을 `plugins/claire`로 설치하세요(빠른 설치 문구·설정 파일은 Claire Bible `/account/mcp`에서도 복사·다운로드 가능). | **`{ag_asset}`** |",
        f"| **Claude** | 파일을 내려받을 필요가 없습니다. Claude 데스크톱 앱의 플러그인 화면에서 마켓플레이스 `{repo}`를 추가해 **`claire`** 플러그인을 설치하고, MCP 엔드포인트 `https://<내-Claire-Bible-서버-주소>/mcp`를 연결하세요(빠른 설정 문구·OAuth 관리는 Claire Bible `/account/mcp`). 일반 채팅 조회 전용은 **플러그인(Plugins)** 사용자 지정 커넥터를 사용하세요. | 없음 (No download needed) |",
        f"| **ChatGPT (Codex)** | 파일을 내려받을 필요가 없습니다. Codex 앱의 플러그인 화면에서 마켓플레이스 `{repo}`를 추가해 **`Claire Bible`** 플러그인을 설치하고, **Settings(설정) → MCP servers → Add server**에서 `https://<내-Claire-Bible-서버-주소>/mcp`를 `claire` 이름으로 등록한 뒤 **Authenticate**를 누르세요(주소 복사·OAuth 관리는 Claire Bible `/account/mcp`, ChatGPT 웹/데스크톱은 `readonly` 커넥터 연결). | 없음 (No download needed). 선택 보강용: `{codex_asset}` |",
        "",
        "## Antigravity Quick Setup (3 Steps)",
        "",
        f"1. Merge `claire` (`https://<your-claire-bible-server>/mcp`) into `~/.gemini/config/mcp_config.json` and extract `{ag_asset}` into `~/.gemini/config/plugins/` as `claire/` (or copy the **Antigravity quick setup prompt** from the Claire Bible `/account/mcp` console page and paste it into Antigravity `+ New Conversation`).",
        "2. Open **`Customizations -> Installed -> MCP Servers`**, click **`Authenticate`** next to **`claire`**, approve `readonly` and `write` in the browser, copy the authorization code, paste it into **`Enter authorization code`**, and click **`Submit`**. When `Allow using this MCP tool?` appears (`claire/<tool>`), pick **`3 Yes, and always allow`** -> **`Submit`**.",
        "3. Run `claire ingest`, `claire regenerate`, or `claire query` (extraction mode is chosen per ingest request, so no global mode switch is needed).",
        "",
        "<details>",
        "<summary>Checksums &amp; CLI Archives (SHA256SUMS &amp; .tar.gz)</summary>",
        "",
        "```bash",
        "sha256sum -c SHA256SUMS --ignore-missing",
        f"tar -xzf {ag_tar} -C ~/.gemini/config/plugins",
        f"tar -xzf {codex_tar} -C /tmp",
        "```",
        "",
        "*(macOS: `shasum -a 256 -c SHA256SUMS --ignore-missing`)*",
        "",
        "</details>",
        "",
    ]
    text = "\n".join(lines)
    _check_rendered_content("release_notes.md", text)
    return _normalize_text(text)


def _json_bytes(obj: Any, *, sort_keys: bool = False) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=sort_keys) + "\n").encode("utf-8")


def _build_deterministic_tar_gz(prefix: str, files: dict[str, bytes]) -> bytes:
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for rel_path in sorted(files):
            data = files[rel_path]
            info = tarfile.TarInfo(name=f"{prefix}/{rel_path}")
            info.size = len(data)
            info.mode = 0o644
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tf.addfile(info, io.BytesIO(data))
    gz_buf = io.BytesIO()
    with gzip.GzipFile(fileobj=gz_buf, mode="wb", mtime=0, compresslevel=9) as gz:
        gz.write(tar_buf.getvalue())
    return gz_buf.getvalue()


def _build_deterministic_zip(prefix: str, files: dict[str, bytes]) -> bytes:
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel_path in sorted(files):
            info = zipfile.ZipInfo(filename=f"{prefix}/{rel_path}", date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, files[rel_path])
    return zip_buf.getvalue()


def build_marketplace(source_dir: Path, *, mcp_tools_file: Path | None = None) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """Validate source tree and return (repo_files, release_files) mappings."""
    _validate_source_tree(source_dir)
    market = _validate_marketplace_meta(source_dir)

    common_dir = source_dir / "common"
    extractor_tmpl = (common_dir / "agents" / "extractor.md.tmpl").read_text(encoding="utf-8")
    ingest_skill_tmpl = (common_dir / "skills" / "ingest" / "SKILL.md.tmpl").read_text(encoding="utf-8")
    regenerate_skill_tmpl = (common_dir / "skills" / "regenerate" / "SKILL.md.tmpl").read_text(encoding="utf-8")
    query_skill_tmpl = (common_dir / "skills" / "query" / "SKILL.md.tmpl").read_text(encoding="utf-8")
    claire_router_tmpl = (common_dir / "skills" / "claire" / "SKILL.md.tmpl").read_text(encoding="utf-8")
    agents_md_tmpl = (common_dir / "rules" / "AGENTS.md.tmpl").read_text(encoding="utf-8")
    runner_tmpl_path = common_dir / "runner" / "SKILL.md.tmpl"
    runner_skill_tmpl = runner_tmpl_path.read_text(encoding="utf-8") if runner_tmpl_path.is_file() else None

    clients_root = source_dir / "clients"
    if not clients_root.is_dir():
        raise BuildValidationError(f"missing clients directory: {clients_root}")
    clients: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_client_ids: set[str] = set()
    for entry in sorted(clients_root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        meta = _validate_client_meta(entry)
        if meta["version"] != market["version"]:
            raise BuildValidationError(f"clients/{entry.name}/client.toml: version {meta['version']!r} must match marketplace.toml version {market['version']!r}")
        if meta["id"] in seen_ids:
            raise BuildValidationError(f"duplicate plugin id: {meta['id']!r}")
        if meta["client_id"] in seen_client_ids:
            raise BuildValidationError(f"duplicate client_id: {meta['client_id']!r}")
        seen_ids.add(meta["id"])
        seen_client_ids.add(meta["client_id"])
        clients.append(meta)

    if not clients:
        raise BuildValidationError("no client definitions found under agent_plugins/clients/")

    repo_files: dict[str, bytes] = {}
    release_files: dict[str, bytes] = {}
    manifest_plugins: list[dict[str, Any]] = []
    claude_marketplace_plugins: list[dict[str, Any]] = []
    codex_marketplace_plugins: list[dict[str, Any]] = []
    bundle_adapters: dict[str, tuple[dict[str, Any], str, str]] = {}

    mcp_tmpl_path = source_dir / "templates" / "mcp_config.json.tmpl"
    if not mcp_tmpl_path.is_file():
        raise BuildValidationError(f"missing required reference template: {mcp_tmpl_path}")
    mcp_tmpl_text = mcp_tmpl_path.read_text(encoding="utf-8")
    _check_rendered_content("templates/mcp_config.json.tmpl", mcp_tmpl_text)
    repo_files["templates/mcp_config.json.tmpl"] = _normalize_text(mcp_tmpl_text)

    for client in clients:
        cid = client["id"]
        plugin_name = client["plugin_name"]
        target = client["target"]
        adapter = client["adapter"]
        tool_prefix = adapter["tool_prefix"]

        if adapter["skill_naming"] == "plugin_colon":
            ingest_skill = "ingest"
            regenerate_skill = "regenerate"
            query_skill = "query"
            ingest_cmd = f"/{plugin_name}:ingest"
            regenerate_cmd = f"/{plugin_name}:regenerate"
            query_cmd = f"/{plugin_name}:query"
            skill_ref_prefix = f"{plugin_name}:"
        elif adapter["skill_naming"] == "single_router":
            cmd_prefix = "$" if target == "codex" else ""
            ingest_skill = f"{plugin_name} ingest"
            regenerate_skill = f"{plugin_name} regenerate"
            query_skill = f"{plugin_name} query"
            ingest_cmd = f"{cmd_prefix}{plugin_name} ingest"
            regenerate_cmd = f"{cmd_prefix}{plugin_name} regenerate"
            query_cmd = f"{cmd_prefix}{plugin_name} query"
            skill_ref_prefix = ""
        else:
            ingest_skill = f"{plugin_name}-ingest"
            regenerate_skill = f"{plugin_name}-regenerate"
            query_skill = f"{plugin_name}-query"
            ingest_cmd = ingest_skill
            regenerate_cmd = regenerate_skill
            query_cmd = query_skill
            skill_ref_prefix = ""

        if adapter["agent_naming"] == "plugin_colon":
            extractor_agent = "extractor"
            extractor_ref = f"{plugin_name}:{extractor_agent}"
        else:
            extractor_agent = f"{plugin_name}-extractor"
            extractor_ref = extractor_agent
        extractor_path = f"agents/{extractor_agent}.md"
        extractor_tools = _format_tool_list(EXTRACTOR_TOOLS, tool_prefix)

        runner_skill = adapter.get("internal_runner_skill") or ""
        runner_ref = f"{skill_ref_prefix}{runner_skill}" if runner_skill else ""
        extractor_mcp_mode = adapter.get("extractor_mcp_mode", "per_tool_list")

        if adapter["supports_allowed_tools"]:
            # No `tools` allow list: an entry of that list needs the full tool name with the server name, which the bundle cannot know. The guard hook holds the allow list.
            extractor_frontmatter = f"disallowedTools: {_format_tool_list(CLAUDE_EXTRACTOR_DENIED_TOOLS)}\nmodel: inherit"
            extra_ingest_tools = (f"Skill({runner_ref})",) if adapter["handoff_mode"] == "forked_internal_skill" else ()
            ingest_allowed = _format_tool_list(INGEST_SKILL_TOOLS, tool_prefix, extra_ingest_tools)
            regenerate_allowed = _format_tool_list(REGENERATE_SKILL_TOOLS, tool_prefix, extra_ingest_tools)
            ingest_frontmatter = f'\nargument-hint: "[url | file path | note | document_id]"\nallowed-tools: {ingest_allowed}'
            regenerate_frontmatter = f'\nargument-hint: "<document_id | title | topic>"\nallowed-tools: {regenerate_allowed}'
            query_frontmatter = f'\nargument-hint: "<question>"\nallowed-tools: {_format_tool_list(QUERY_SKILL_TOOLS, tool_prefix)}'
        else:
            if extractor_mcp_mode == "inherit_mcp":
                extractor_frontmatter = "subagent: true\nmainAgent: false\ntools: [send_message]\ninheritMcp: true"
            else:
                extractor_frontmatter = f"subagent: true\nmainAgent: false\ntools: {extractor_tools}"
            ingest_frontmatter = ""
            regenerate_frontmatter = ""
            query_frontmatter = ""

        extractor_mcp_note = (
            '\n\nInvoke each Claire Bible MCP tool via `call_mcp_tool` with `ServerName: "claire"`, `ToolName: "<tool_name>"`, and `Arguments: {...}` (or directly if exposed as eager tools). Never call any other MCP server or tool.'
            if extractor_mcp_mode == "inherit_mcp"
            else (
                "\n\nThe Claire Bible tools are the tools of one MCP server. The name of that server is not fixed: each tool has the name `mcp__<server>__<tool>`. Use the server that the caller names (`server=<server name>`). "
                "If the caller names no server, use the one connected server that has `extract_read`; if more than one server has it, stop and tell the caller to name the server. A guard stops each call of a tool that is not one of the permitted extraction tools."
            )
            if adapter["guard_mode"] == "claude_pre_tool_use_hook"
            else ""
        )

        if adapter["handoff_mode"] == "forked_internal_skill":
            ingest_handoff_note = (
                f"\n\n## Handoff to `{extractor_ref}` via `{runner_ref}`\n\n"
                f"To hand a `document_id` to `{extractor_ref}`, call the `{runner_ref}` skill with `document_id`, your exact active LLM model ID, and the name of the Claire Bible server (for example `<document_id> model=<active_model_id> server=<server name>`); `{extractor_ref}` inherits the main session model (`model: inherit`). "
                "Never read raw staged sources in the main conversation; that forked skill executes inside the isolated subagent where Claire Bible MCP tools are approved. "
                f"Call the Agent tool with subagent type `{extractor_ref}` only when `{runner_ref}` is not available."
            )
        else:
            ingest_handoff_note = ""

        if target == "antigravity":
            model_handoff_note = (
                "\n\n## Subagent Model Inheritance & Model Name Handoff\n\n"
                f"- Always invoke `{extractor_ref}` using `invoke_subagent` with `Model: \"inherit\"` so it runs on the exact same model as the main agent.\n"
                f"- Before invoking `{extractor_ref}`, resolve your exact active LLM model ID to pass in `Prompt` (for example `Active LLM model: <model_id> — set payload.model to \"<model_id>\"`):\n"
                "  1. Use the exact plain model ID if it is already present in your current session context.\n"
                "  2. Otherwise, read the latest entry with a `\"model\"` field (for example `\"type\": \"PLANNER_RESPONSE\"`) from your own conversation transcript at `<appDataDir>/brain/<conversation-id>/.system_generated/logs/transcript.jsonl` (`<Artifact Directory Path>/.system_generated/logs/transcript.jsonl`) and pass that exact `\"model\"` value in `Prompt`.\n"
                "  3. Never guess or fabricate a model name; omit it only when unavailable."
            )
        elif target == "codex":
            model_handoff_note = _codex_skill_notes(extractor_ref)
        else:
            model_handoff_note = ""

        replacements = {
            "CLIENT_ID": client["client_id"],
            "AGENT_NAME": client["agent_name"],
            "MARKETPLACE_REPO": market["repo"],
            "PLUGIN_ID": cid,
            "PLUGIN_NAME": plugin_name,
            "VERSION": client["version"],
            "INGEST_SKILL": ingest_skill,
            "REGENERATE_SKILL": regenerate_skill,
            "QUERY_SKILL": query_skill,
            "INGEST_CMD": ingest_cmd,
            "REGENERATE_CMD": regenerate_cmd,
            "QUERY_CMD": query_cmd,
            "INTERNAL_RUNNER_SKILL": runner_skill,
            "INGEST_SERVER_NOTE": _claude_server_note(extractor_ref, probe_tool="extract_stage", access="write", hands_off=True) if adapter["guard_mode"] == "claude_pre_tool_use_hook" else "",
            "QUERY_SERVER_NOTE": _claude_server_note(extractor_ref, probe_tool="entity_search", access="read", hands_off=False) if adapter["guard_mode"] == "claude_pre_tool_use_hook" else "",
            "EXTRACTOR_AGENT": extractor_agent,
            "EXTRACTOR_REF": extractor_ref,
            "EXTRACTOR_PATH": CODEX_EXTRACTOR_REFERENCE if target == "codex" else extractor_path,
            "EXTRACTOR_TOOLS": extractor_tools,
            "EXTRACTOR_FRONTMATTER": extractor_frontmatter,
            "EXTRACTOR_MCP_NOTE": extractor_mcp_note,
            "INGEST_SKILL_FRONTMATTER": ingest_frontmatter,
            "REGENERATE_SKILL_FRONTMATTER": regenerate_frontmatter,
            "QUERY_SKILL_FRONTMATTER": query_frontmatter,
            "INGEST_HANDOFF_NOTE": ingest_handoff_note,
            "MODEL_HANDOFF_NOTE": model_handoff_note,
        }
        plugin_rel_root = f"plugins/{target}/{plugin_name}"
        bundle_adapters[f"{plugin_rel_root}/"] = (adapter, extractor_ref, extractor_path)
        plugin_bundle_files: dict[str, bytes] = {}

        readme_tmpl_path = client["dir"] / "README.md.tmpl"
        if not readme_tmpl_path.is_file():
            raise BuildValidationError(f"{client['dir']}: missing README.md.tmpl for {target} target")
        plugin_bundle_files["README.md"] = _normalize_text(_render_template(readme_tmpl_path.read_text(encoding="utf-8"), replacements))
        plugin_bundle_files[extractor_path] = _normalize_text(_render_template(extractor_tmpl, replacements))
        rendered_ingest = _render_template(ingest_skill_tmpl, replacements)
        rendered_regenerate = _render_template(regenerate_skill_tmpl, replacements)
        rendered_query = _render_template(query_skill_tmpl, replacements)
        if adapter["skill_naming"] == "single_router":
            router_replacements = {
                **replacements,
                "INGEST_BODY": _demote_markdown_headings(_strip_frontmatter(rendered_ingest), 1).strip(),
                "REGENERATE_BODY": _demote_markdown_headings(_strip_frontmatter(rendered_regenerate), 1).strip(),
                "QUERY_BODY": _demote_markdown_headings(_strip_frontmatter(rendered_query), 1).strip(),
            }
            plugin_bundle_files[f"skills/{plugin_name}/SKILL.md"] = _normalize_text(
                _render_template(claire_router_tmpl, router_replacements)
            )
        else:
            plugin_bundle_files[f"skills/{ingest_skill}/SKILL.md"] = _normalize_text(rendered_ingest)
            plugin_bundle_files[f"skills/{regenerate_skill}/SKILL.md"] = _normalize_text(rendered_regenerate)
            plugin_bundle_files[f"skills/{query_skill}/SKILL.md"] = _normalize_text(rendered_query)

        if adapter["handoff_mode"] == "forked_internal_skill":
            if runner_skill_tmpl is None:
                raise BuildValidationError(f"missing required runner template: {runner_tmpl_path}")
            plugin_bundle_files[f"skills/{runner_skill}/SKILL.md"] = _normalize_text(_render_template(runner_skill_tmpl, replacements))

        if adapter["guard_mode"] == "claude_pre_tool_use_hook":
            ingest_command = f"/{plugin_name}:{ingest_skill}" if adapter["skill_naming"] == "plugin_colon" else ingest_skill
            plugin_bundle_files[CLAUDE_HOOKS_PATH] = claude_guard_hooks(extractor_ref, ingest_command=ingest_command)
        elif adapter["guard_mode"] == "rules":
            plugin_bundle_files["rules/AGENTS.md"] = _normalize_text(_render_template(agents_md_tmpl, replacements))

        if target == "claude":
            claude_display_name = client["display_name"] or client["name"]
            plugin_manifest = {
                "name": plugin_name,
                "displayName": claude_display_name,
                "version": client["version"],
                "description": client["description"],
                "icon": f"./{CLAUDE_PLUGIN_ICON}",
                "author": {"name": market["owner_name"]},
                "repository": f"https://github.com/{market['repo']}",
                "license": client["license"],
                "keywords": ["claire-bible", "mcp", "knowledge-graph", "extraction"],
            }
            plugin_bundle_files[".claude-plugin/plugin.json"] = _json_bytes(plugin_manifest)
            claude_marketplace_plugins.append({
                "name": plugin_name,
                "displayName": claude_display_name,
                "source": f"./{plugin_rel_root}",
                "description": client["description"],
                "version": client["version"],
                "license": client["license"],
            })
        elif target == "antigravity":
            antigravity_manifest = {
                "name": plugin_name,
                "displayName": client["display_name"],
                "version": client["version"],
                "description": client["description"],
                "logo": "assets/logo.svg",
                "author": {"name": market["owner_name"]},
                "homepage": f"https://github.com/{market['repo']}#antigravity",
                "repository": f"https://github.com/{market['repo']}",
                "suggestedPrompts": client["suggested_prompts"],
            }
            plugin_bundle_files["plugin.json"] = _json_bytes(antigravity_manifest)
        elif target == "codex":
            codex_manifest = {
                "name": plugin_name,
                "version": client["version"],
                "description": client["description"],
                "author": {"name": market["owner_name"]},
                "homepage": f"https://github.com/{market['repo']}#chatgpt",
                "repository": f"https://github.com/{market['repo']}",
                "license": client["license"],
                "keywords": ["claire-bible", "mcp", "knowledge-graph", "extraction"],
                "skills": "./skills/",
                "interface": {
                    "displayName": client["display_name"] or client["name"],
                    "composerIcon": f"./{CODEX_PLUGIN_COMPOSER_ICON}",
                    "logo": f"./{CODEX_PLUGIN_LOGO}",
                },
            }
            plugin_bundle_files[".codex-plugin/plugin.json"] = _json_bytes(codex_manifest)
            plugin_bundle_files[f"agents/{extractor_agent}.toml"] = _render_codex_extractor_toml(
                extractor_agent,
                plugin_bundle_files[extractor_path].decode("utf-8"),
            )
            plugin_bundle_files[f"skills/{plugin_name}/{CODEX_EXTRACTOR_REFERENCE}"] = _normalize_text(_strip_frontmatter(plugin_bundle_files[extractor_path].decode("utf-8")).strip() + "\n")
            plugin_bundle_files[f"skills/{plugin_name}/{CODEX_SKILL_METADATA}"] = _render_codex_skill_metadata(client["display_name"] or client["name"])
            codex_marketplace_plugins.append({
                "name": plugin_name,
                "source": {"source": "local", "path": f"./{plugin_rel_root}"},
                "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                "category": "Productivity",
            })
        else:
            raise BuildValidationError(f"unsupported build adapter for target {target!r}")

        overrides_dir = client["dir"] / "overrides"
        if overrides_dir.is_dir():
            for ov_path in sorted(overrides_dir.rglob("*"), key=lambda p: p.as_posix()):
                if not ov_path.is_file():
                    continue
                rel_ov = ov_path.relative_to(overrides_dir).as_posix()
                if ov_path.suffix.lower() in BINARY_ASSET_SUFFIXES:
                    plugin_bundle_files[rel_ov] = ov_path.read_bytes()
                    continue
                raw_text = ov_path.read_text(encoding="utf-8")
                if rel_ov.endswith(".tmpl"):
                    rel_out = rel_ov[:-5]
                    plugin_bundle_files[rel_out] = _normalize_text(_render_template(raw_text, replacements))
                else:
                    plugin_bundle_files[rel_ov] = _normalize_text(raw_text)

        _check_bundle_conformance(
            plugin_rel_root,
            plugin_name,
            plugin_bundle_files,
            adapter,
            extractor_ref,
            ingest_skill,
            query_skill,
            regenerate_skill=regenerate_skill,
        )

        file_entries: list[dict[str, Any]] = []
        for rel_file, data in sorted(plugin_bundle_files.items()):
            repo_rel = f"{plugin_rel_root}/{rel_file}"
            if Path(rel_file).suffix.lower() in BINARY_ASSET_SUFFIXES:
                if not data.startswith(PNG_SIGNATURE):
                    raise BuildValidationError(f"{repo_rel}: not a PNG file")
            else:
                _check_rendered_content(repo_rel, data.decode("utf-8"))
            repo_files[repo_rel] = data
            file_entries.append({
                "path": rel_file,
                "sha256": _sha256_bytes(data),
                "size": len(data),
            })

        manifest_plugins.append({
            "id": cid,
            "plugin_name": plugin_name,
            "client_id": client["client_id"],
            "target": target,
            "version": client["version"],
            "required_scopes": client["required_scopes"],
            "path": plugin_rel_root,
            "files": file_entries,
        })

        tar_name = f"{cid}-v{client['version']}.tar.gz"
        zip_name = f"{cid}-v{client['version']}.zip"
        release_files[tar_name] = _build_deterministic_tar_gz(plugin_name, plugin_bundle_files)
        release_files[zip_name] = _build_deterministic_zip(plugin_name, plugin_bundle_files)

    if not claude_marketplace_plugins:
        raise BuildValidationError("at least one claude target plugin is required for .claude-plugin/marketplace.json")

    claude_marketplace = {
        "name": market["name"],
        "owner": {"name": market["owner_name"]},
        "metadata": {
            "description": market["description"],
            "version": market["version"],
        },
        "plugins": claude_marketplace_plugins,
    }
    repo_files[".claude-plugin/marketplace.json"] = _json_bytes(claude_marketplace)
    _check_rendered_content(".claude-plugin/marketplace.json", repo_files[".claude-plugin/marketplace.json"].decode("utf-8"))

    if codex_marketplace_plugins:
        codex_marketplace = {
            "name": market["name"],
            "interface": {"displayName": market["owner_name"]},
            "plugins": codex_marketplace_plugins,
        }
        repo_files[".agents/plugins/marketplace.json"] = _json_bytes(codex_marketplace)
        _check_rendered_content(".agents/plugins/marketplace.json", repo_files[".agents/plugins/marketplace.json"].decode("utf-8"))

    manifest_doc = {
        "name": market["name"],
        "repo": market["repo"],
        "version": market["version"],
        "plugins": sorted(manifest_plugins, key=lambda item: str(item["id"])),
    }
    repo_files["manifest.json"] = _json_bytes(manifest_doc, sort_keys=True)
    _check_rendered_content("manifest.json", repo_files["manifest.json"].decode("utf-8"))

    readme_bytes = _normalize_text(_render_top_readme(market, clients))
    _check_rendered_content("README.md", readme_bytes.decode("utf-8"))
    repo_files["README.md"] = readme_bytes

    docs_dir = source_dir / "docs"
    if not docs_dir.is_dir():
        raise BuildValidationError(f"missing docs directory: {docs_dir}")
    doc_replacements = {
        "MARKETPLACE_REPO": market["repo"],
        "VERSION": market["version"],
    }
    for doc_name in (
        "antigravity.ko.md.tmpl",
        "antigravity.en.md.tmpl",
        "claude.ko.md.tmpl",
        "claude.en.md.tmpl",
        "chatgpt.ko.md.tmpl",
        "chatgpt.en.md.tmpl",
    ):
        doc_path = docs_dir / doc_name
        if not doc_path.is_file():
            raise BuildValidationError(f"missing guide template: {doc_path}")
        rendered_doc = _render_template(doc_path.read_text(encoding="utf-8"), doc_replacements)
        out_rel = f"docs/{doc_name[:-5]}"
        _check_rendered_content(out_rel, rendered_doc)
        repo_files[out_rel] = _normalize_text(rendered_doc)

    if mcp_tools_file is not None:
        _verify_mcp_contracts(repo_files, mcp_tools_file, bundle_adapters)

    checksum_lines = [f"{_sha256_bytes(release_files[name])}  {name}" for name in sorted(release_files)]
    release_files["SHA256SUMS"] = ("\n".join(checksum_lines) + "\n").encode("utf-8")

    return repo_files, release_files


def build_release_notes(source_dir: Path) -> bytes:
    """Validate source metadata and render GitHub Release notes."""
    _validate_source_tree(source_dir)
    market = _validate_marketplace_meta(source_dir)
    clients_root = source_dir / "clients"
    if not clients_root.is_dir():
        raise BuildValidationError(f"missing clients directory: {clients_root}")
    clients = [_validate_client_meta(entry) for entry in sorted(clients_root.iterdir(), key=lambda p: p.name) if entry.is_dir()]
    if not clients:
        raise BuildValidationError("no client definitions found under agent_plugins/clients/")
    return render_release_notes(market, clients)


def write_build_outputs(out_dir: Path, repo_files: dict[str, bytes], release_files: dict[str, bytes], *, release_notes: bytes | None = None) -> None:
    """Write built repo and release outputs cleanly to out_dir."""
    repo_out = out_dir / "repo"
    releases_out = out_dir / "releases"
    for target in (repo_out, releases_out):
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)
    for rel_path, data in sorted(repo_files.items()):
        dest = repo_out / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    for filename, data in sorted(release_files.items()):
        dest = releases_out / filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    if release_notes is not None:
        (out_dir / "release_notes.md").write_bytes(release_notes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate agent_plugins/ and build fofwisdom/claire-agents outputs.")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE_DIR, help="Path to agent_plugins source directory")
    parser.add_argument("--out", type=Path, default=None, help="Output directory for repo/ and releases/")
    parser.add_argument("--check", action="store_true", help="Run all validation gates and dry-run build")
    parser.add_argument("--mcp-tools-file", type=Path, default=DEFAULT_MCP_TOOLS_FILE, help="Path to mcp_tools.py for MCP contract check")
    args = parser.parse_args(argv)

    if not args.check and args.out is None:
        parser.error("pass --check or --out <dir>")

    try:
        repo_files, release_files = build_marketplace(args.source, mcp_tools_file=args.mcp_tools_file)
        release_notes = build_release_notes(args.source)
        if args.out is not None:
            write_build_outputs(args.out, repo_files, release_files, release_notes=release_notes)
        elif args.check:
            with tempfile.TemporaryDirectory() as tmp_dir:
                write_build_outputs(Path(tmp_dir), repo_files, release_files, release_notes=release_notes)
    except BuildValidationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"OK: built {len(repo_files)} repo files and {len(release_files)} release files from {args.source}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
