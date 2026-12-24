"""Contract tests for CLI execution surfaces (docs/PRINCIPLES.md C5)."""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
from pathlib import Path
from typing import Any

from claire.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
AGENTS_MD_BYTE_LIMIT = 24_000

_BARE_CLAIRE_RE = re.compile(r"(?<![\w./-])claire\s+([a-z][a-z0-9-]*)")
_CB_MANUSCRIPT_RE = re.compile(
    r"\./cb-manuscript\s+(?:(dev)\s+)?([a-z][a-z0-9-]*)(?:\s+(--advanced))?(?:\s+([a-z][a-z0-9-]*))?"
)
_LOCAL_PREFIX_RE = re.compile(r"uv\s+run\s+(?:--[^\s]+\s+)*$")
_APP_PREFIX_RE = re.compile(r"\./cb-manuscript\s+(?:dev\s+)?app\s+(?:--advanced\s+)?$")
_MCP_OR_NAME_PREFIX_RE = re.compile(r"(?:add|--name)\s+$")
_PYTHON_MOD_PREFIX_RE = re.compile(r"\b(?:python|python3)\s+-m\s+$")
_PROSE_ARTICLE_PREFIX_RE = re.compile(r"\b(?:the|a|an)\s+$", re.IGNORECASE)

_DOC_EXPLICIT_INVALID_MARKERS = (
    "never invent",
    "never tell an operator",
    "blocked",
    "rejected",
    "invalid choice",
    "not implemented",
    "유효하지 않은",
    "차단",
    "미구현",
    "존재하지 않는",
)

# Pre-existing documentation references to unimplemented planned `account release-username` command (COMMANDS.md §3.17).
_KNOWN_UNIMPLEMENTED_DOC_COMMANDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("docs/implementation/ACCOUNTS.md", "account"),
        ("docs/implementation/COMMANDS.md", "account"),
    }
)


def _claire_subcommands() -> frozenset[str]:
    parser = build_parser()
    subcommands: set[str] = set()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            subcommands.update(action.choices.keys())
    return frozenset(subcommands)


def _load_cb_manuscript_module() -> Any:
    path = ROOT / "ops" / "cb_manuscript.py"
    spec = importlib.util.spec_from_file_location("cb_manuscript_contract", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cb_manuscript_surface_tables() -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
    mod = _load_cb_manuscript_module()
    parser = mod.build_parser()
    top_commands = set(mod.PASSTHROUGH_COMMANDS) | {"dev"}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            top_commands.update(action.choices.keys())
    dev_only_commands = frozenset({"devnet", "toolbox"})
    app_one_off = frozenset(mod.APP_ONE_OFF_COMMANDS)
    app_guarded = frozenset(mod.APP_GUARDED_COMMANDS)
    return frozenset(top_commands), dev_only_commands, app_one_off, app_guarded


def _find_bare_claire_violations(label: str, text: str, subcommands: frozenset[str]) -> list[str]:
    violations: list[str] = []
    for match in _BARE_CLAIRE_RE.finditer(text):
        subcommand = match.group(1)
        if subcommand not in subcommands:
            continue
        start = match.start()
        prefix = text[max(0, start - 48) : start]
        if _LOCAL_PREFIX_RE.search(prefix):
            continue
        if _APP_PREFIX_RE.search(prefix):
            continue
        if _MCP_OR_NAME_PREFIX_RE.search(prefix):
            continue
        if _PYTHON_MOD_PREFIX_RE.search(prefix):
            continue
        # Skip natural-language prose such as "Install the claire plugin (...)".
        if subcommand == "plugin" and _PROSE_ARTICLE_PREFIX_RE.search(prefix):
            continue
        line_no = text.count("\n", 0, start) + 1
        snippet = text[max(0, start - 20) : min(len(text), match.end() + 40)].replace("\n", "\\n")
        violations.append(f"{label}:{line_no}: {snippet}")
    return violations


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                ids.add(id(node.body[0].value))
    return ids


def _line_documents_invalid_command(line: str, prev_line: str) -> bool:
    combined = f"{prev_line}\n{line}".lower()
    return any(marker in combined for marker in _DOC_EXPLICIT_INVALID_MARKERS)


def test_agents_md_declares_cli_execution_surfaces_within_budget() -> None:
    agents_md = ROOT / "AGENTS.md"
    raw = agents_md.read_bytes()
    assert len(raw) <= AGENTS_MD_BYTE_LIMIT, f"AGENTS.md exceeds {AGENTS_MD_BYTE_LIMIT} bytes: {len(raw)}"
    text = raw.decode("utf-8")
    for token in (
        "./cb-manuscript",
        "./cb-manuscript app",
        "./cb-manuscript app --advanced",
        "./cb-manuscript update",
        "uv run claire",
        "docs/implementation/COMMANDS.md",
    ):
        assert token in text, f"AGENTS.md missing required token: {token}"


def test_no_bare_claire_cli_commands_in_operator_ui_and_i18n() -> None:
    subcommands = _claire_subcommands()
    violations: list[str] = []

    for pattern in ("src/bible/**/*.js", "src/bible/**/*.html"):
        for path in sorted(ROOT.glob(pattern)):
            if not path.is_file() or "vendor" in path.parts:
                continue
            rel = str(path.relative_to(ROOT))
            violations.extend(_find_bare_claire_violations(rel, path.read_text(encoding="utf-8"), subcommands))

    for locale in ("en", "ko"):
        path = ROOT / "src" / "claire" / "i18n" / "locales" / f"{locale}.json"
        rel = str(path.relative_to(ROOT))
        data = json.loads(path.read_text(encoding="utf-8"))
        for key, value in data.items():
            if key == "cli.preflight.header" or not isinstance(value, str):
                continue
            violations.extend(_find_bare_claire_violations(f"{rel}::{key}", value, subcommands))

    py_files = (
        sorted(ROOT.glob("src/claire/accounts/**/*.py"))
        + sorted(ROOT.glob("src/claire/api/**/*.py"))
        + [
            ROOT / "src/claire/ops/status.py",
            ROOT / "src/claire/plugin_host/service.py",
            ROOT / "src/claire/ingest/service.py",
        ]
    )
    for path in py_files:
        if not path.is_file():
            continue
        rel = str(path.relative_to(ROOT))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        doc_ids = _docstring_node_ids(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
                violations.extend(_find_bare_claire_violations(f"{rel}@L{node.lineno}", node.value, subcommands))

    assert not violations, "Operator-facing bare `claire <cmd>` strings found:\n" + "\n".join(violations)


def test_no_invalid_top_level_cb_manuscript_commands_in_repo() -> None:
    top_commands, dev_only_commands, app_one_off, app_guarded = _cb_manuscript_surface_tables()
    violations: list[str] = []

    src_files = sorted(
        p for p in (ROOT / "src").rglob("*") if p.is_file() and "vendor" not in p.parts and p.suffix in {".py", ".js", ".html", ".json", ".css"}
    )
    doc_files = [
        ROOT / "AGENTS.md",
        ROOT / "README.md",
        *sorted((ROOT / "docs" / "implementation").glob("*.md")),
    ]
    gemini_rule = ROOT / ".gemini" / "rules" / "agentic-cli.md"
    if gemini_rule.is_file():
        doc_files.append(gemini_rule)

    for path in [*src_files, *doc_files]:
        rel = str(path.relative_to(ROOT))
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        for idx, line in enumerate(lines):
            prev_line = lines[idx - 1] if idx > 0 else ""
            if _line_documents_invalid_command(line, prev_line):
                continue
            for match in _CB_MANUSCRIPT_RE.finditer(line):
                is_dev, token, advanced, sub = match.groups()
                if is_dev and token in dev_only_commands:
                    continue
                if token not in top_commands:
                    violations.append(f"{rel}:{idx + 1}: invalid top-level command `./cb-manuscript {token}`")
                    continue
                if token != "app" or not sub:
                    continue
                if (rel, sub) in _KNOWN_UNIMPLEMENTED_DOC_COMMANDS:
                    continue
                if sub not in app_one_off and sub not in app_guarded:
                    violations.append(f"{rel}:{idx + 1}: invalid app command `./cb-manuscript app {sub}`")
                    continue
                if advanced:
                    continue
                if sub in app_guarded:
                    violations.append(f"{rel}:{idx + 1}: guarded app command missing `--advanced`: `./cb-manuscript app {sub}`")
                    continue
                if sub in {"tbox-reconcile", "recanonicalize"}:
                    snippet = re.split(r"[`|;)]", line[match.end() : match.end() + 120], maxsplit=1)[0]
                    if "--apply" in snippet:
                        violations.append(f"{rel}:{idx + 1}: guarded `--apply` command missing `--advanced`: `./cb-manuscript app {sub}`")

    assert not violations, "Invalid `./cb-manuscript` command references found:\n" + "\n".join(violations)
