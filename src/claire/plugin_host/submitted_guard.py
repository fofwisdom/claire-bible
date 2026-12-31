"""Deterministic security gates (Gates A, B, C, and E) for agent-submitted ingest adapter plugins.

Design: ``docs/design/AGENT_SUBMITTED_INGEST_ADAPTER_DESIGN.md``. The server never imports or executes submitted plugin code before Gates A through D pass. Gate E runs only in an isolated subprocess with a minimal clean environment and blocked outbound sockets.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from ..core.config import ROOT
from ..ingest.fetchers.zip_limits import MAX_ZIP_COMPRESSION_RATIO, read_zip_member_limited
from ..ingest.hosts import host_matches_any, url_host
from . import STATE_ENABLED, STATE_OVERLAP, SUBMITTED_PUBLISHER, TYPE_INGEST_ADAPTER
from .discovery import PluginStatus, overlap_hosts
from .manifest import ID_RE, MANIFEST_FILE, Manifest, ManifestError, parse_manifest, publisher_of

MAX_ARCHIVE_BYTES = 256 * 1024
MAX_DECOMPRESSED_BYTES = 1024 * 1024
MAX_ARCHIVE_FILES = 20
ALLOWED_SUFFIXES: frozenset[str] = frozenset({".toml", ".py", ".md", ".html", ".json", ".txt"})
MAX_PY_LINES = 400
MAX_PY_BYTES = 32 * 1024

ALLOWED_IMPORT_PREFIXES: tuple[str, ...] = (
    "claire.plugin_sdk",
    "lxml",
    "lxml.html",
    "lxml.etree",
    "lxml.html.builder",
    "__future__",
    "re",
    "json",
    "html",
    "urllib.parse",
    "datetime",
    "dataclasses",
    "typing",
    "collections",
    "math",
    "itertools",
    "functools",
    "unicodedata",
    "base64",
    "hashlib",
)

_EXACT_OR_SUBMODULE_IMPORTS: frozenset[str] = frozenset(
    {
        "claire.plugin_sdk",
        "__future__",
        "re",
        "json",
        "html",
        "urllib.parse",
        "datetime",
        "dataclasses",
        "typing",
        "collections",
        "math",
        "itertools",
        "functools",
        "unicodedata",
        "base64",
        "hashlib",
    }
)

_ALLOWED_LXML_MODULES: frozenset[str] = frozenset(
    {
        "lxml",
        "lxml.html",
        "lxml.etree",
        "lxml.html.builder",
    }
)

_FORBIDDEN_LXML_IMPORTS: frozenset[str] = frozenset({"parse", "iterparse", "html5parser", "soupparser"})
_FORBIDDEN_XML_KEYWORDS: frozenset[str] = frozenset({"resolve_entities", "load_dtd", "no_network"})

FORBIDDEN_BUILTINS: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "open",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "breakpoint",
        "input",
        "__import__",
    }
)

FORBIDDEN_DUNDERS: frozenset[str] = frozenset(
    {
        "__import__",
        "__builtins__",
        "__subclasses__",
        "__mro__",
        "__bases__",
        "__globals__",
        "__code__",
        "__class__",
        "__dict__",
        "__loader__",
        "__spec__",
        "__traceback__",
        "__closure__",
        "__defaults__",
        "__kwdefaults__",
        "__func__",
        "__self__",
        "__wrapped__",
    }
)

FORBIDDEN_FRAME_ATTRS: frozenset[str] = frozenset(
    {
        "gi_frame",
        "gi_code",
        "gi_yieldfrom",
        "cr_frame",
        "cr_code",
        "cr_await",
        "ag_frame",
        "ag_code",
        "ag_await",
        "tb_frame",
        "tb_next",
        "f_builtins",
        "f_globals",
        "f_locals",
        "f_back",
        "f_code",
        "func_globals",
        "func_code",
        "func_closure",
        "cell_contents",
        "format_map",
    }
)

TROJAN_BIDI_CHARS: frozenset[str] = frozenset(
    {
        "\u202a",
        "\u202b",
        "\u202c",
        "\u202d",
        "\u202e",
        "\u2066",
        "\u2067",
        "\u2068",
        "\u2069",
    }
)

_MAX_STDIO_CHARS = 8192
_RESULT_SENTINEL = "CLAIRE_GATE_E_RESULT:"


class SubmittedArchiveError(ValueError):
    """Gate A failed on a submitted plugin archive."""


def compute_archive_files_digest(files: Mapping[str, bytes]) -> str:
    """Compute the canonical plugin digest matching ``plugin_host.files.folder_digest``."""
    lines = [f"{hashlib.sha256(files[rel]).hexdigest()}  {rel}" for rel in sorted(files)]
    return "sha256:" + hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def parse_submitted_manifest_bytes(raw: bytes) -> Manifest:
    """Parse ``plugin.toml`` bytes without writing files or importing plugin code."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ManifestError(f"{MANIFEST_FILE} is not valid UTF-8: {exc}") from exc
    if any(ch in TROJAN_BIDI_CHARS for ch in text):
        raise ManifestError(f"{MANIFEST_FILE} contains bidirectional control characters")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"{MANIFEST_FILE} cannot be read: {exc}") from exc
    return parse_manifest(data)


def unpack_and_validate_zip(archive_bytes: bytes, plugin_id: str) -> dict[str, bytes]:
    """Gate A: validate and unpack a ZIP archive in memory without touching the file system."""
    if not isinstance(plugin_id, str) or not ID_RE.fullmatch(plugin_id):
        raise SubmittedArchiveError(f"plugin_id {plugin_id!r} must match <publisher>.<name>")
    if not isinstance(archive_bytes, (bytes, bytearray)) or len(archive_bytes) == 0:
        raise SubmittedArchiveError("archive is empty")
    if len(archive_bytes) > MAX_ARCHIVE_BYTES:
        raise SubmittedArchiveError(f"archive size {len(archive_bytes)} exceeds limit {MAX_ARCHIVE_BYTES}")
    try:
        zf = zipfile.ZipFile(io.BytesIO(archive_bytes), "r")
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError) as exc:
        raise SubmittedArchiveError(f"archive is not a valid ZIP file: {exc}") from exc

    files: dict[str, bytes] = {}
    seen_raw_names: set[str] = set()
    total_decompressed = 0
    file_count = 0

    with zf:
        infolist = zf.infolist()
        if not infolist:
            raise SubmittedArchiveError("archive contains no entries")
        if len(infolist) > MAX_ARCHIVE_FILES * 4:
            raise SubmittedArchiveError(f"archive contains too many entries ({len(infolist)})")

        for info in infolist:
            raw_name = info.filename
            if not raw_name or "\x00" in raw_name:
                raise SubmittedArchiveError("archive contains an invalid entry name")
            if raw_name in seen_raw_names:
                raise SubmittedArchiveError(f"duplicate archive entry {raw_name!r}")
            seen_raw_names.add(raw_name)

            if info.flag_bits & 0x1:
                raise SubmittedArchiveError(f"encrypted archive entry {raw_name!r} is not allowed")
            if "\\" in raw_name:
                raise SubmittedArchiveError(f"archive entry {raw_name!r} contains a backslash")
            if raw_name.startswith("/") or ":" in raw_name:
                raise SubmittedArchiveError(f"archive entry {raw_name!r} must be a relative path")

            unix_filetype = (info.external_attr >> 16) & 0o170000
            if unix_filetype == stat.S_IFLNK:
                raise SubmittedArchiveError(f"archive entry {raw_name!r} is a symbolic link")
            if unix_filetype not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise SubmittedArchiveError(f"archive entry {raw_name!r} is not a regular file or directory")

            is_dir = info.is_dir() or raw_name.endswith("/") or unix_filetype == stat.S_IFDIR
            stripped = raw_name[:-1] if raw_name.endswith("/") else raw_name
            if not stripped:
                raise SubmittedArchiveError(f"archive entry {raw_name!r} is empty")
            parts = stripped.split("/")
            if any(part in ("", ".", "..") for part in parts):
                raise SubmittedArchiveError(f"archive entry {raw_name!r} contains an unsafe path segment")
            if "__pycache__" in parts:
                raise SubmittedArchiveError(f"archive entry {raw_name!r} must not include __pycache__")
            if parts[0] != plugin_id:
                raise SubmittedArchiveError(f"archive entry {raw_name!r} must be under root folder '{plugin_id}/'")

            if is_dir:
                continue
            if len(parts) < 2:
                raise SubmittedArchiveError(f"archive entry {raw_name!r} must be inside '{plugin_id}/'")

            relpath = "/".join(parts[1:])
            if relpath in files:
                raise SubmittedArchiveError(f"duplicate normalized archive entry {relpath!r}")

            suffix = PurePosixPath(relpath).suffix
            if not suffix or suffix.lower() != suffix or suffix not in ALLOWED_SUFFIXES:
                raise SubmittedArchiveError(f"archive entry {relpath!r} has disallowed suffix {suffix!r}")

            file_count += 1
            if file_count > MAX_ARCHIVE_FILES:
                raise SubmittedArchiveError(f"archive file count exceeds limit {MAX_ARCHIVE_FILES}")

            remaining_budget = MAX_DECOMPRESSED_BYTES - total_decompressed
            try:
                content = read_zip_member_limited(zf, raw_name, max_bytes=max(0, remaining_budget), label="plugin archive")
            except (ValueError, zipfile.BadZipFile, OSError, EOFError, RuntimeError) as exc:
                raise SubmittedArchiveError(str(exc)) from exc

            if info.compress_type != zipfile.ZIP_STORED and len(content) > 16 * 1024 and len(content) > max(1, info.compress_size) * MAX_ZIP_COMPRESSION_RATIO:
                raise SubmittedArchiveError(f"archive entry {relpath!r} exceeds compression ratio limit ({MAX_ZIP_COMPRESSION_RATIO}:1)")

            total_decompressed += len(content)
            if total_decompressed > MAX_DECOMPRESSED_BYTES:
                raise SubmittedArchiveError(f"total decompressed size exceeds limit {MAX_DECOMPRESSED_BYTES}")
            files[relpath] = content

    if MANIFEST_FILE not in files:
        raise SubmittedArchiveError(f"required file {MANIFEST_FILE!r} is missing from '{plugin_id}/'")
    if "__init__.py" not in files:
        raise SubmittedArchiveError(f"required file '__init__.py' is missing from '{plugin_id}/'")

    return dict(sorted(files.items()))


def validate_submitted_manifest(
    manifest: Manifest,
    *,
    plugin_id: str,
    failed_url: str,
    existing_statuses: Sequence[PluginStatus] = (),
) -> list[str]:
    """Gate B: validate manifest fields, host scope, zero elevated permissions, and zero active overlap."""
    findings: list[str] = []
    if manifest.id != plugin_id:
        findings.append(f"manifest id {manifest.id!r} does not match submitted plugin_id {plugin_id!r}")
    if publisher_of(manifest.id) != SUBMITTED_PUBLISHER:
        findings.append(f"manifest publisher {publisher_of(manifest.id)!r} must be {SUBMITTED_PUBLISHER!r}")
    if manifest.type != TYPE_INGEST_ADAPTER:
        findings.append(f"manifest type {manifest.type!r} must be {TYPE_INGEST_ADAPTER!r}")
    if manifest.api != 1:
        findings.append(f"manifest api {manifest.api} must be 1")

    if not manifest.provides:
        findings.append("manifest [[provides]] must define at least one entry")
    all_provide_hosts: list[str] = []
    for idx, provide in enumerate(manifest.provides):
        if provide.kind != "web_adapter":
            findings.append(f"provides[{idx}].kind {provide.kind!r} must be 'web_adapter'")
        if "*" in provide.hosts:
            findings.append(f"provides[{idx}].hosts must not contain wildcard '*'")
        all_provide_hosts.extend(provide.hosts)

    if "*" in manifest.permissions.network:
        findings.append("permissions.network must not contain wildcard '*'")
    if manifest.permissions.private_network is not False:
        findings.append("permissions.private_network must be false")
    if manifest.permissions.network_modules != ():
        findings.append("permissions.network_modules must be empty")
    if manifest.permissions.executables != ():
        findings.append("permissions.executables must be empty")
    if manifest.permissions.providers != ():
        findings.append("permissions.providers must be empty")
    if manifest.requires.distributions != ():
        findings.append("requires.distributions must be empty")
    if manifest.requires.executables != ():
        findings.append("requires.executables must be empty")

    cleaned_url = (failed_url or "").strip()
    scheme = urlsplit(cleaned_url).scheme.lower() if cleaned_url else ""
    target_host = url_host(cleaned_url) if scheme in ("http", "https") else None
    if scheme not in ("http", "https") or not target_host:
        findings.append("failed_url must be an http or https URL with a valid host")
    elif all_provide_hosts and not host_matches_any(target_host, all_provide_hosts):
        findings.append(f"failed_url host {target_host!r} does not match any pattern in provides.hosts")

    for status in existing_statuses:
        if status.id == plugin_id or status.manifest is None or status.manifest.type != manifest.type:
            continue
        is_active = status.state in (STATE_ENABLED, STATE_OVERLAP) or bool(status.record and status.record.get("enabled"))
        if not is_active:
            continue
        shared = overlap_hosts(manifest, status.manifest)
        if shared:
            findings.append(f"provides overlaps with enabled plugin {status.id!r} on {', '.join(shared)}")

    return findings


def _is_allowed_module(module_name: str) -> bool:
    if module_name in _ALLOWED_LXML_MODULES:
        return True
    for allowed in _EXACT_OR_SUBMODULE_IMPORTS:
        if module_name == allowed or module_name.startswith(allowed + "."):
            return True
    return False


def check_submitted_source(source: str, filename: str) -> list[str]:
    """Gate C: check one Python file for Trojan Source characters, size caps, strict import allowlist, and forbidden AST constructs."""
    findings: list[str] = []
    if "\x00" in source:
        findings.append(f"{filename}:1: NUL byte is not allowed")
    encoded_len = len(source.encode("utf-8"))
    if encoded_len > MAX_PY_BYTES:
        findings.append(f"{filename}:1: file size {encoded_len} bytes exceeds limit {MAX_PY_BYTES}")
    lines = source.splitlines()
    if len(lines) > MAX_PY_LINES:
        findings.append(f"{filename}:{MAX_PY_LINES + 1}: line count {len(lines)} exceeds limit {MAX_PY_LINES}")

    for lineno, line in enumerate(lines, start=1):
        for ch in line:
            if ch in TROJAN_BIDI_CHARS:
                findings.append(f"{filename}:{lineno}: bidirectional control character U+{ord(ch):04X} is not allowed")
                break

    try:
        tree = ast.parse(source, filename=filename)
    except (SyntaxError, ValueError) as exc:
        lineno = getattr(exc, "lineno", 0) or 1
        findings.append(f"{filename}:{lineno}: syntax error: {exc}")
        return findings

    max_relative_level = len(PurePosixPath(filename).parts)
    bare_lxml_aliases: set[str] = set()
    bare_urllib_aliases: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = alias.name
                if not _is_allowed_module(mod):
                    continue
                if alias.asname is None:
                    top = mod.split(".", 1)[0]
                    if top == "lxml":
                        bare_lxml_aliases.add("lxml")
                    elif top == "urllib":
                        bare_urllib_aliases.add("urllib")
                elif mod == "lxml":
                    bare_lxml_aliases.add(alias.asname)

    allowed_root_name_nodes: set[int] = set()
    allowed_type_name_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in bare_urllib_aliases and node.attr == "parse":
                allowed_root_name_nodes.add(id(node.value))
            elif node.value.id in bare_lxml_aliases and node.attr in ("html", "etree"):
                allowed_root_name_nodes.add(id(node.value))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "type":
            if len(node.args) == 1 and not node.keywords and not isinstance(node.args[0], ast.Starred):
                allowed_type_name_nodes.add(id(node.func))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = alias.name
                if not _is_allowed_module(mod):
                    findings.append(f"{filename}:{node.lineno}: import {mod!r} is not in the submitted plugin allowlist")

        elif isinstance(node, ast.ImportFrom):
            if any(alias.name == "*" for alias in node.names):
                findings.append(f"{filename}:{node.lineno}: wildcard import '*' is not allowed")
            if node.level > 0:
                if node.level > max_relative_level:
                    findings.append(f"{filename}:{node.lineno}: relative import escapes the plugin package")
                continue
            mod = node.module or ""
            if mod == "urllib":
                for alias in node.names:
                    if alias.name != "parse":
                        findings.append(f"{filename}:{node.lineno}: import 'urllib.{alias.name}' is not in the submitted plugin allowlist")
                continue
            if mod == "lxml":
                for alias in node.names:
                    sub = f"lxml.{alias.name}"
                    if sub not in _ALLOWED_LXML_MODULES:
                        findings.append(f"{filename}:{node.lineno}: import {sub!r} is not in the submitted plugin allowlist")
                continue
            if not _is_allowed_module(mod):
                findings.append(f"{filename}:{node.lineno}: import from {mod!r} is not in the submitted plugin allowlist")
                continue
            if mod in ("lxml.etree", "lxml.html"):
                for alias in node.names:
                    if alias.name in _FORBIDDEN_LXML_IMPORTS:
                        findings.append(f"{filename}:{node.lineno}: '{mod}.{alias.name}' is not allowed; parse strings in memory instead")

        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_BUILTINS:
                findings.append(f"{filename}:{node.lineno}: forbidden builtin {node.id!r} is not allowed")
            elif node.id in FORBIDDEN_DUNDERS:
                findings.append(f"{filename}:{node.lineno}: forbidden dunder {node.id!r} is not allowed")
            elif node.id == "type" and id(node) not in allowed_type_name_nodes:
                findings.append(f"{filename}:{node.lineno}: 3-argument, dynamic, or aliased type() usage is not allowed")
            elif node.id in bare_urllib_aliases and id(node) not in allowed_root_name_nodes:
                findings.append(f"{filename}:{node.lineno}: root module {node.id!r} may only be accessed directly as '{node.id}.parse'")
            elif node.id in bare_lxml_aliases and id(node) not in allowed_root_name_nodes:
                findings.append(f"{filename}:{node.lineno}: root module {node.id!r} may only be accessed directly as '{node.id}.html' or '{node.id}.etree'")

        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_DUNDERS:
                findings.append(f"{filename}:{node.lineno}: forbidden dunder attribute {node.attr!r} is not allowed")
            elif node.attr in FORBIDDEN_FRAME_ATTRS:
                findings.append(f"{filename}:{node.lineno}: forbidden frame or reflection attribute {node.attr!r} is not allowed")
            elif node.attr == "import_module":
                findings.append(f"{filename}:{node.lineno}: dynamic import 'import_module' is not allowed")
            elif isinstance(node.value, ast.Name) and node.value.id in bare_urllib_aliases and node.attr != "parse":
                findings.append(f"{filename}:{node.lineno}: attribute '{node.value.id}.{node.attr}' is not allowed; only 'urllib.parse' is permitted")
            elif isinstance(node.value, ast.Name) and node.value.id in bare_lxml_aliases and node.attr not in ("html", "etree"):
                findings.append(f"{filename}:{node.lineno}: attribute '{node.value.id}.{node.attr}' is not in the submitted plugin allowlist")
            elif node.attr in _FORBIDDEN_LXML_IMPORTS and not (isinstance(node.value, ast.Name) and node.value.id == "urllib"):
                findings.append(f"{filename}:{node.lineno}: '.{node.attr}' is not allowed; parse strings in memory with fromstring")

        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg in _FORBIDDEN_XML_KEYWORDS:
                    findings.append(f"{filename}:{node.lineno}: XML parser option {kw.arg!r} is not allowed")

    return findings


def _check_entry_module_present(paths: set[str], manifest: Manifest | None) -> list[str]:
    if manifest is None:
        return []
    rel_base = manifest.entry_module.replace(".", "/")
    if f"{rel_base}.py" not in paths and f"{rel_base}/__init__.py" not in paths:
        return [f"plugin.toml: entry module {manifest.entry_module!r} is missing from archive files"]
    return []


def check_submitted_files(files: Mapping[str, bytes], manifest: Manifest | None = None) -> list[str]:
    """Gate C over an in-memory ``{relpath: bytes}`` archive dictionary."""
    findings: list[str] = []
    findings.extend(_check_entry_module_present(set(files), manifest))
    for relpath in sorted(files):
        raw = files[relpath]
        if relpath.endswith(".py"):
            if len(raw) > MAX_PY_BYTES:
                findings.append(f"{relpath}:1: file size {len(raw)} bytes exceeds limit {MAX_PY_BYTES}")
                continue
            try:
                source = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                findings.append(f"{relpath}:1: file is not valid UTF-8: {exc}")
                continue
            findings.extend(check_submitted_source(source, relpath))
    return findings


def check_submitted_folder(folder: Path, manifest: Manifest | None = None) -> list[str]:
    """Gate C over an unpacked plugin directory on disk."""
    findings: list[str] = []
    present: set[str] = set()
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder)
        if rel.parts and "__pycache__" in rel.parts:
            continue
        if path.is_file():
            present.add(rel.as_posix())
        if path.suffix != ".py" or not path.is_file():
            continue
        rel_posix = rel.as_posix()
        try:
            size = path.stat().st_size
        except OSError as exc:
            findings.append(f"{rel_posix}:1: cannot stat file: {exc}")
            continue
        if size > MAX_PY_BYTES:
            findings.append(f"{rel_posix}:1: file size {size} bytes exceeds limit {MAX_PY_BYTES}")
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            findings.append(f"{rel_posix}:1: cannot read UTF-8 source: {exc}")
            continue
        findings.extend(check_submitted_source(source, rel_posix))
    findings.extend(_check_entry_module_present(present, manifest))
    return findings


_CONFORMANCE_SUBPROCESS_CODE = """
import json
import socket
import sys
from pathlib import Path

plugin_dir = Path(sys.argv[1]).resolve()
src_dir = sys.argv[2]
sentinel = sys.argv[3]

if src_dir not in sys.path:
    sys.path.insert(0, src_dir)


def _blocked_network(*_args, **_kwargs):
    raise OSError("network access is disabled in isolated plugin conformance checks")


socket.create_connection = _blocked_network
socket.getaddrinfo = _blocked_network
socket.gethostbyname = _blocked_network
socket.gethostbyname_ex = _blocked_network
socket.socket.connect = _blocked_network
socket.socket.connect_ex = _blocked_network
socket.socket.sendto = _blocked_network
socket.socket.bind = _blocked_network

tests_dir = plugin_dir / "tests"
tests_found = tests_dir.is_dir() and any(tests_dir.rglob("test_*.py"))


def _emit(payload):
    print(sentinel + json.dumps(payload, sort_keys=True), flush=True)


try:
    from claire.plugin_host import ORIGIN_SUBMITTED, STATE_ENABLED
    from claire.plugin_host.discovery import PluginStatus
    from claire.plugin_host.files import folder_digest
    from claire.plugin_host.manifest import read_manifest
    from claire.plugin_host.runtime import register_plugin
    from claire.plugin_sdk import BaseWebAdapter

    manifest = read_manifest(plugin_dir)
    digest = folder_digest(plugin_dir, check_owner=False)
    status = PluginStatus(
        id=manifest.id,
        origin=ORIGIN_SUBMITTED,
        path=plugin_dir,
        plugin_type=manifest.type,
        manifest=manifest,
        digest=digest,
        state=STATE_ENABLED,
    )
    _module_name, ctx = register_plugin(status, fresh=True)
    for entry in ctx.entries:
        if entry.kind != "web_adapter" or not isinstance(entry.cls, type) or not issubclass(entry.cls, BaseWebAdapter):
            raise TypeError(f"entry {entry.name!r} must register a BaseWebAdapter subclass")
except BaseException as exc:
    _emit({
        "registration_ok": False,
        "tests_found": tests_found,
        "tests_passed": None,
        "error": f"{type(exc).__name__}: {exc}",
    })
    sys.exit(2)

if not tests_found:
    _emit({
        "registration_ok": True,
        "tests_found": False,
        "tests_passed": None,
        "error": None,
    })
    sys.exit(0)

try:
    import pytest

    rc = int(pytest.main(["-q", "--tb=short", "--no-header", "-p", "no:cacheprovider", "-o", "addopts=", str(tests_dir)]))
except BaseException as exc:
    _emit({
        "registration_ok": True,
        "tests_found": True,
        "tests_passed": False,
        "error": f"pytest error: {type(exc).__name__}: {exc}",
    })
    sys.exit(1)

passed = rc == 0
_emit({
    "registration_ok": True,
    "tests_found": True,
    "tests_passed": passed,
    "error": None if passed else f"pytest exited with code {rc}",
})
sys.exit(0 if passed else 1)
"""


def _truncate_stdio(value: str | bytes | None) -> str:
    if value is None:
        return ""
    text = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
    if len(text) <= _MAX_STDIO_CHARS:
        return text
    return text[:_MAX_STDIO_CHARS] + "\n...[truncated]"


def _write_verified_files(target_dir: Path, files: Mapping[str, bytes]) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(target_dir, 0o755)
    root_resolved = target_dir.resolve()
    for relpath, content in sorted(files.items()):
        parts = PurePosixPath(relpath).parts
        if not parts or any(p in ("", ".", "..") for p in parts):
            raise SubmittedArchiveError(f"unsafe relative path {relpath!r}")
        dest = target_dir.joinpath(*parts)
        if not dest.resolve().is_relative_to(root_resolved):
            raise SubmittedArchiveError(f"path {relpath!r} escapes target folder")
        parent = dest.parent
        parent.mkdir(parents=True, exist_ok=True)
        cur = parent
        while cur != target_dir and cur.is_relative_to(target_dir):
            os.chmod(cur, 0o755)
            cur = cur.parent
        dest.write_bytes(content)
        os.chmod(dest, 0o644)


def run_isolated_conformance_subprocess(
    files: dict[str, bytes],
    *,
    plugin_id: str,
    timeout_seconds: float = 10.0,
) -> dict[str, Any]:
    """Gate E: verify ``register(ctx) == [[provides]]`` and offline ``tests/`` inside a clean isolated subprocess."""
    if not ID_RE.fullmatch(plugin_id):
        return {
            "passed": False,
            "registration_ok": False,
            "tests_found": False,
            "tests_passed": None,
            "stdout": "",
            "stderr": "",
            "error": f"invalid plugin_id {plugin_id!r}",
        }

    tests_found = any(rel.startswith("tests/") and PurePosixPath(rel).name.startswith("test_") and rel.endswith(".py") for rel in files)
    temp_root = Path(tempfile.mkdtemp(prefix="claire_plugin_gate_e_"))
    try:
        os.chmod(temp_root, 0o755)
        plugin_dir = temp_root / plugin_id
        sub_tmp = temp_root / "_tmp"
        sub_tmp.mkdir(parents=True, exist_ok=True)
        os.chmod(sub_tmp, 0o700)
        _write_verified_files(plugin_dir, files)

        clean_env = {
            "PATH": "/usr/bin:/bin",
            "CLAIRE_ALLOW_PRIVATE_NETWORKS": "0",
            "PYTHONPATH": str(Path(ROOT) / "src"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": str(sub_tmp),
        }

        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-c", _CONFORMANCE_SUBPROCESS_CODE, str(plugin_dir), str(Path(ROOT) / "src"), _RESULT_SENTINEL],
                cwd=str(plugin_dir),
                env=clean_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return {
                "passed": False,
                "registration_ok": False,
                "tests_found": tests_found,
                "tests_passed": None,
                "stdout": _truncate_stdio(exc.stdout),
                "stderr": _truncate_stdio(exc.stderr),
                "error": f"isolated conformance check timed out after {timeout_seconds}s",
            }

        parsed_payload: dict[str, Any] | None = None
        kept_lines: list[str] = []
        for line in (proc.stdout or "").splitlines():
            if line.startswith(_RESULT_SENTINEL):
                try:
                    parsed_payload = json.loads(line[len(_RESULT_SENTINEL) :])
                except json.JSONDecodeError:
                    kept_lines.append(line)
            else:
                kept_lines.append(line)

        clean_stdout = _truncate_stdio("\n".join(kept_lines))
        clean_stderr = _truncate_stdio(proc.stderr)

        if parsed_payload is None:
            return {
                "passed": False,
                "registration_ok": False,
                "tests_found": tests_found,
                "tests_passed": None,
                "stdout": clean_stdout,
                "stderr": clean_stderr,
                "error": f"conformance subprocess exited with code {proc.returncode} without a result report",
            }

        registration_ok = bool(parsed_payload.get("registration_ok"))
        reported_tests_found = bool(parsed_payload.get("tests_found"))
        tests_passed = parsed_payload.get("tests_passed")
        if tests_passed is not None:
            tests_passed = bool(tests_passed)
        error = parsed_payload.get("error")
        passed = bool(registration_ok and (tests_passed is not False) and proc.returncode == 0)
        return {
            "passed": passed,
            "registration_ok": registration_ok,
            "tests_found": reported_tests_found,
            "tests_passed": tests_passed,
            "stdout": clean_stdout,
            "stderr": clean_stderr,
            "error": str(error) if error is not None else None,
        }
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


__all__ = [
    "ALLOWED_IMPORT_PREFIXES",
    "ALLOWED_SUFFIXES",
    "FORBIDDEN_BUILTINS",
    "FORBIDDEN_DUNDERS",
    "FORBIDDEN_FRAME_ATTRS",
    "MAX_ARCHIVE_BYTES",
    "MAX_ARCHIVE_FILES",
    "MAX_DECOMPRESSED_BYTES",
    "MAX_PY_BYTES",
    "MAX_PY_LINES",
    "TROJAN_BIDI_CHARS",
    "SubmittedArchiveError",
    "check_submitted_files",
    "check_submitted_folder",
    "check_submitted_source",
    "compute_archive_files_digest",
    "parse_submitted_manifest_bytes",
    "run_isolated_conformance_subprocess",
    "unpack_and_validate_zip",
    "validate_submitted_manifest",
]
