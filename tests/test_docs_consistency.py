"""Tests that the current-state documents still match the repository.

Scope is the documents that describe the present: ``README.md``, ``docs/*.md``,
and ``docs/implementation/*.md``. ``docs/design/`` is a historical record and is
not checked here.
"""

from __future__ import annotations

import ast
import copy
import re
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from claire.core.config import Settings
from claire.core.provider_manager import DEFAULT_PROVIDERS_CONFIG, ProviderManager

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
CURRENT_DOCS = sorted([ROOT / "README.md", *DOCS.glob("*.md"), *(DOCS / "implementation").glob("*.md")])
IMPL_DOCS = sorted((DOCS / "implementation").glob("*.md"))
ENV_DOC = DOCS / "implementation" / "ENVIRONMENT_VARIABLES.md"

_LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")
_CODE_PATH = re.compile(r"`((?:src|tests|ops|scripts|e2e)/[\w./-]+)`")
_SYMBOL_POINTER = re.compile(r"`((?:src|tests|ops|scripts)/[\w./-]+\.py)::([A-Za-z_][\w.]*)`")
_BACKTICK_LINE_REF = re.compile(r"`[^`\n]*\.(?:py|js|css|html|sh|ts):[0-9]+[^`\n]*`")
_FRAGMENT_LINE_REF = re.compile(r"(?:[\w./-]+\.(?:py|js|css|html|sh|ts)|\]\([^)\s#]+)#L[0-9]+")
_ENV_ROW = re.compile(r"^\|\s*`([A-Z][A-Z0-9_]+)`\s*\|\s*([^|]*)\|", re.M)

# Variables read outside ``Settings`` (compose, cb-manuscript, deploy scripts).
_INFRA_SOURCES = [
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.dev.yml",
    "cb-manuscript",
    "deploy.sh",
    ".env.example",
    ".env.dev.example",
    ".env.deploy.example",
]

# Rows whose documented default is not the ``Settings`` field default, with the reason.
_DEFAULT_EXEMPT = {
    "CLAIRE_ENVIRONMENT": "required in every env file; the field default is empty",
}

# Gitignored runtime/installed directories mentioned in operational instructions; absent in clean CI checkouts.
_GENERATED_CODE_PATHS = {"e2e/node_modules"}


def _rel(p: Path) -> str:
    return str(p.relative_to(ROOT))


@pytest.mark.parametrize("doc", CURRENT_DOCS, ids=_rel)
def test_relative_links_resolve(doc: Path) -> None:
    text = doc.read_text(encoding="utf-8")
    broken = [
        target
        for target in _LINK.findall(text)
        if not target.startswith(("http://", "https://", "mailto:"))
        and not (doc.parent / target).resolve().exists()
    ]
    assert not broken, f"{_rel(doc)}: broken links {broken}"


@pytest.mark.parametrize("doc", CURRENT_DOCS, ids=_rel)
def test_code_paths_exist(doc: Path) -> None:
    text = doc.read_text(encoding="utf-8")
    missing = sorted({p for p in _CODE_PATH.findall(text) if p.rstrip("/") not in _GENERATED_CODE_PATHS and not (ROOT / p.rstrip("/")).exists()})
    assert not missing, f"{_rel(doc)}: paths not in repository {missing}"


def _iter_target_names(targets: Sequence[ast.expr]) -> Iterator[str]:
    """Yield assigned identifier names from simple or unpacked assignment targets."""
    for target in targets:
        if isinstance(target, ast.Name):
            yield target.id
        elif isinstance(target, (ast.Tuple, ast.List)):
            yield from _iter_target_names(target.elts)


def _find_in_body(body: Sequence[ast.stmt], name: str) -> ast.stmt | bool | None:
    """Find a top-level or class-body definition or assignment matching ``name``."""
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and stmt.name == name:
            return stmt
        if isinstance(stmt, ast.Assign) and name in _iter_target_names(stmt.targets):
            return True
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == name:
            return True
    return None


def resolve_python_symbol(source: str, symbol: str) -> bool:
    """Return True if ``symbol`` (e.g. ``fn``, ``CONST``, or ``Class.attr``) exists in Python ``source``."""
    if not symbol:
        return False
    tree = ast.parse(source)
    parts = symbol.split(".")
    node = _find_in_body(tree.body, parts[0])
    if node is None:
        return False
    for part in parts[1:]:
        if not isinstance(node, ast.ClassDef):
            return False
        node = _find_in_body(node.body, part)
        if node is None:
            return False
    return True


def find_line_number_references(text: str) -> list[str]:
    """Return hardcoded backtick file:line references and #L<line> source fragment links in ``text``."""
    return [*_BACKTICK_LINE_REF.findall(text), *_FRAGMENT_LINE_REF.findall(text)]


@pytest.mark.parametrize("doc", CURRENT_DOCS, ids=_rel)
def test_symbol_pointers_resolve(doc: Path) -> None:
    text = doc.read_text(encoding="utf-8")
    missing: list[str] = []
    parsed_sources: dict[Path, str] = {}
    for rel_path, symbol in sorted(set(_SYMBOL_POINTER.findall(text))):
        target = ROOT / rel_path
        if not target.is_file():
            missing.append(f"{rel_path}::{symbol} (file missing)")
            continue
        source = parsed_sources.setdefault(target, target.read_text(encoding="utf-8"))
        if not resolve_python_symbol(source, symbol):
            missing.append(f"{rel_path}::{symbol}")
    assert not missing, f"{_rel(doc)}: unresolved symbol pointers {missing}"


@pytest.mark.parametrize("doc", IMPL_DOCS, ids=_rel)
def test_no_hardcoded_line_numbers(doc: Path) -> None:
    refs = find_line_number_references(doc.read_text(encoding="utf-8"))
    assert not refs, f"{_rel(doc)}: hardcoded line-number references {refs}"


def test_resolve_python_symbol_synthetic_cases() -> None:
    sample = "\n".join(
        [
            "MODULE_CONST = 1",
            "TYPED_ATTR: str = 'ok'",
            "def sync_fn():",
            "    return 1",
            "async def async_fn():",
            "    return 2",
            "class SampleClass:",
            "    class_attr = 3",
            "    typed_class_attr: int = 4",
            "    def method(self):",
            "        return 5",
            "    async def async_method(self):",
            "        return 6",
        ]
    )
    assert resolve_python_symbol(sample, "MODULE_CONST")
    assert resolve_python_symbol(sample, "TYPED_ATTR")
    assert resolve_python_symbol(sample, "sync_fn")
    assert resolve_python_symbol(sample, "async_fn")
    assert resolve_python_symbol(sample, "SampleClass")
    assert resolve_python_symbol(sample, "SampleClass.class_attr")
    assert resolve_python_symbol(sample, "SampleClass.typed_class_attr")
    assert resolve_python_symbol(sample, "SampleClass.method")
    assert resolve_python_symbol(sample, "SampleClass.async_method")
    assert not resolve_python_symbol(sample, "missing_symbol")
    assert not resolve_python_symbol(sample, "SampleClass.missing_method")
    assert not resolve_python_symbol(sample, "sync_fn.nested")
    assert not resolve_python_symbol(sample, "")


def test_find_line_number_references_synthetic_cases() -> None:
    clean = "Use `src/claire/api/security.py::ROUTE_POLICY` and [API](API_HTTP_CONTRACT.md) on `http://127.0.0.1:8766`."
    assert find_line_number_references(clean) == []

    bad = "See `src/claire/api/security.py:42`, `src/bible/static/js/app.js:10-20`, and [pages](../../src/bible/web/pages.py#L15)."
    assert find_line_number_references(bad) == [
        "`src/claire/api/security.py:42`",
        "`src/bible/static/js/app.js:10-20`",
        "](../../src/bible/web/pages.py#L15",
    ]


def _env_rows() -> dict[str, str]:
    rows: dict[str, str] = {}
    for name, default_cell in _ENV_ROW.findall(ENV_DOC.read_text(encoding="utf-8")):
        rows.setdefault(name, default_cell.strip())
    return rows


def _settings_defaults() -> dict[str, object]:
    """Effective defaults: ``Settings`` field defaults overlaid with the providers.json defaults."""
    defaults = {f.alias: f.default for f in Settings.model_fields.values() if f.alias}
    manager = ProviderManager.__new__(ProviderManager)
    manager.get_config = lambda: copy.deepcopy(DEFAULT_PROVIDERS_CONFIG)
    for field, value in ProviderManager.get_settings_dict(manager).items():
        alias = Settings.model_fields[field].alias
        if alias and value not in ("", None):
            defaults[alias] = value
    return defaults


def test_every_setting_is_documented() -> None:
    missing = sorted(set(_settings_defaults()) - set(_env_rows()))
    assert not missing, f"Settings aliases missing from {_rel(ENV_DOC)}: {missing}"


def test_every_documented_variable_exists() -> None:
    sources = [*ROOT.glob("src/**/*.py"), *ROOT.glob("ops/**/*.py"), *ROOT.glob("sidecar/**/*.py"), *ROOT.glob("sidecar/**/*.ts")]
    sources += [ROOT / p for p in _INFRA_SOURCES if (ROOT / p).is_file()]
    corpus = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in sources)
    aliases = set(_settings_defaults())
    unknown = sorted(
        name
        for name in _env_rows()
        if name not in aliases and not re.search(rf"\b{name}\b", corpus)
    )
    assert not unknown, f"{_rel(ENV_DOC)} documents variables no code reads: {unknown}"


def _matches(default: object, cell: str) -> bool:
    values = re.findall(r"`([^`]*)`", cell)
    if isinstance(default, bool):
        accepted = {"1", "true", "True"} if default else {"0", "false", "False"}
        return any(v in accepted for v in values)
    if isinstance(default, (int, float)):
        for v in values:
            try:
                if float(v) == float(default):
                    return True
            except ValueError:
                continue
        return False
    if default == "":
        return '""' in values or cell.startswith('`""`')
    return str(default) in values


def test_documented_defaults_match_settings() -> None:
    rows = _env_rows()
    mismatched = []
    for alias, default in sorted(_settings_defaults().items()):
        if alias not in rows or alias in _DEFAULT_EXEMPT:
            continue
        if default is None or not isinstance(default, (bool, int, float, str)):
            continue
        if not _matches(default, rows[alias]):
            mismatched.append(f"{alias}: code={default!r} doc={rows[alias]!r}")
    assert not mismatched, "defaults differ from Settings:\n" + "\n".join(mismatched)
