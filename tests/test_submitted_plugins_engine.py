"""Tests for agent-submitted ingest adapter security gates (Gates A-E), submission store, policies, fail-closed auto-activation, and hot-loading."""

from __future__ import annotations

import base64
import io
import json
import os
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from claire.core.config import ProviderUnavailableError, get_settings
from claire.plugin_host import ORIGIN_SUBMITTED, SUBMITTED_PUBLISHER
from claire.plugin_host import runtime as rt
from claire.plugin_host.files import folder_digest
from claire.plugin_host.service import list_plugins, start_store, update_submission_policies
from claire.plugin_host.submissions import (
    MAX_SUBMISSIONS_PER_HOUR,
    STATUS_APPROVED_ACTIVE,
    STATUS_PENDING_REVIEW,
    STATUS_REJECTED_ADMIN,
    STATUS_REJECTED_STATIC,
    STATUS_REVIEWED_APPROVE,
    STATUS_REVIEWED_NEEDS_HUMAN,
    STATUS_REVIEWED_REJECT,
    STATUS_REVIEW_ERROR,
    STATUS_REVOKED,
    SubmissionError,
    approve_submission,
    build_adapter_authoring_guide,
    get_submission,
    list_submissions,
    reject_submission,
    review_submission,
    submissions_db_path,
    submit_adapter_archive,
)
from claire.plugin_host.submitted_guard import (
    MAX_ARCHIVE_BYTES,
    MAX_ARCHIVE_FILES,
    MAX_DECOMPRESSED_BYTES,
    MAX_PY_BYTES,
    MAX_PY_LINES,
    SubmittedArchiveError,
    check_submitted_source,
    compute_archive_files_digest,
    parse_submitted_manifest_bytes,
    run_isolated_conformance_subprocess,
    unpack_and_validate_zip,
    validate_submitted_manifest,
)
from claire.store import auth_db
from claire.store import db as dbm
from claire.store import plugins as store

COMMIT = "9d9fe049793f1fa04eaf1386b8e34af896b70ae6"


def _make_manifest(
    plugin_id: str = "submitted.portal_news",
    *,
    name: str = "portal_news",
    kind: str = "web_adapter",
    hosts: list[str] | None = None,
    network: list[str] | None = None,
    revision: int = 1,
    api: int = 1,
    private_network: bool = False,
    network_modules: list[str] | None = None,
    executables: list[str] | None = None,
    providers: list[str] | None = None,
    req_distributions: list[str] | None = None,
    req_executables: list[str] | None = None,
) -> str:
    use_hosts = hosts if hosts is not None else ["news.portal.test"]
    use_net = network if network is not None else list(use_hosts)
    return f"""manifest = 1
id = "{plugin_id}"
type = "ingest_adapter"
revision = {revision}
core_commit = "{COMMIT}"
api = {api}
entry = "adapter:register"
license = "MIT"
maturity = "experimental"
maintainers = []

[text.en]
name = "{name}"
description = "Test submitted web adapter."

[[provides]]
kind = "{kind}"
name = "{name}"
priority = 40
hosts = {json.dumps(use_hosts)}
source_types = ["web"]

[permissions]
network = {json.dumps(use_net)}
private_network = {"true" if private_network else "false"}
network_modules = {json.dumps(network_modules or [])}
executables = {json.dumps(executables or [])}
providers = {json.dumps(providers or [])}

[requires]
distributions = {json.dumps(req_distributions or [])}
executables = {json.dumps(req_executables or [])}
"""


def _make_adapter_code(
    *,
    name: str = "portal_news",
    hosts: tuple[str, ...] = ("news.portal.test",),
    marker: str = "v1",
) -> str:
    return f"""from __future__ import annotations

import html
import re
from urllib.parse import urlsplit
from lxml import html as lh
from lxml.html import builder as E
from claire.plugin_sdk import BaseWebAdapter, PluginContext, WebAdapterResult, extract_html

_SPACE_RE = re.compile(r"\\s+")
_ctx: PluginContext | None = None


def register(ctx: PluginContext) -> None:
    global _ctx
    _ctx = ctx
    ctx.web_adapter(PortalAdapter, name={name!r}, priority=40, hosts={hosts!r})


class PortalAdapter(BaseWebAdapter):
    @classmethod
    def name(cls) -> str:
        return {name!r}

    @classmethod
    def try_fetch(cls, url: str, **kwargs):
        if not urlsplit(url).hostname:
            return None
        title_text = _SPACE_RE.sub(" ", html.unescape("Portal {marker}"))
        doc = lh.tostring(
            E.HTML(
                E.HEAD(E.META(property="og:title", content=title_text)),
                E.BODY(E.P("Body paragraph from {marker}. " * 10)),
            ),
            encoding="unicode",
        )
        title, text, links, anchors, _err, images = extract_html(doc, url)
        return WebAdapterResult(title=title, text=text, links=links, anchors=anchors, images=images)
"""


def _build_zip_bytes(
    plugin_id: str,
    files: Mapping[str, str | bytes],
    *,
    root_prefix: str | None = None,
    compress: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    prefix = plugin_id if root_prefix is None else root_prefix
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compress) as zf:
        for rel, content in files.items():
            full = f"{prefix}/{rel}" if prefix else rel
            raw = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(full, raw)
    return buf.getvalue()


def _valid_plugin_files(
    plugin_id: str = "submitted.portal_news",
    *,
    name: str = "portal_news",
    hosts: list[str] | None = None,
    revision: int = 1,
    marker: str = "v1",
) -> dict[str, str]:
    use_hosts = hosts or ["news.portal.test"]
    return {
        "plugin.toml": _make_manifest(plugin_id, name=name, hosts=use_hosts, revision=revision),
        "__init__.py": "",
        "adapter.py": _make_adapter_code(name=name, hosts=tuple(use_hosts), marker=marker),
        "README.md": "# Portal News Adapter\n",
    }


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@pytest.fixture
def engine_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    os.chmod(tmp_path, 0o755)
    project = tmp_path / "app" / "plugins"
    folder = tmp_path / "var" / "plugins"
    data_dir = tmp_path / "data"
    for d in (project / "ingest_adapter", folder, data_dir):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o755)
    os.chmod(project, 0o755)

    # Seed one locked project plugin so start_store() initializes server_settings['plugins'] per O7.
    proj_pid = "claire.seed_site"
    proj_dir = project / "ingest_adapter" / proj_pid
    proj_dir.mkdir(parents=True)
    os.chmod(proj_dir, 0o755)
    (proj_dir / "plugin.toml").write_text(
        _make_manifest(proj_pid, name="seed_site", hosts=["seed.claire.test"]),
        encoding="utf-8",
    )
    (proj_dir / "__init__.py").write_text("", encoding="utf-8")
    (proj_dir / "adapter.py").write_text(
        _make_adapter_code(name="seed_site", hosts=("seed.claire.test",)),
        encoding="utf-8",
    )
    for f in proj_dir.iterdir():
        os.chmod(f, 0o644)

    from claire.plugin_host.lock import LockItem, render_lock

    seed_digest = folder_digest(proj_dir)
    lock_file = project / "project.lock"
    lock_file.write_text(render_lock({proj_pid: LockItem(proj_pid, 1, seed_digest)}), encoding="utf-8")
    os.chmod(lock_file, 0o644)

    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()

    monkeypatch.setenv("CLAIRE_DB_PATH", str(db_file))
    monkeypatch.setenv("CLAIRE_PLUGINS_DIR", str(folder))
    get_settings.cache_clear()
    monkeypatch.setattr(rt, "project_plugin_folder", lambda: project)
    rt.runtime()._loaded.clear()
    rt.runtime()._failed.clear()
    rt.runtime()._invalid.clear()
    rt.runtime().invalidate()
    start_store()
    yield type("EngineEnv", (), {"project": project, "folder": folder, "data_dir": data_dir, "db": db_file})
    get_settings.cache_clear()
    rt.runtime().invalidate()


# --- Store backward compatibility & policies --------------------------------------


def test_store_legacy_parse_and_submission_policy_persistence(engine_env):
    conn = dbm.connect(engine_env.db)
    try:
        legacy_json = json.dumps({"initialized_at": 1763500000.0, "auto_enable_new": True, "records": {}})
        conn.execute(
            "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, NULL) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (store.SETTING_KEY, legacy_json, 1763500000.0),
        )
        conn.commit()

        parsed = store.read_records(conn)
        assert parsed is not None
        assert parsed.agent_adapter_submission_policy == "members"
        assert parsed.auto_review_submitted_adapters is False
        assert parsed.auto_activate_reviewed_adapters is False

        updated = store.set_submission_policies(
            conn,
            submission_policy="admin_only",
            auto_review=True,
            auto_activate=True,
            changed_by=1,
        )
        assert updated.agent_adapter_submission_policy == "admin_only"
        assert updated.auto_review_submitted_adapters is True
        assert updated.auto_activate_reviewed_adapters is True

        # Toggling auto_enable_new preserves all three submission policy fields.
        after_toggle = store.set_auto_enable_new(conn, False, changed_by=1)
        assert after_toggle.agent_adapter_submission_policy == "admin_only"
        assert after_toggle.auto_review_submitted_adapters is True
        assert after_toggle.auto_activate_reviewed_adapters is True

        with pytest.raises(ValueError, match="agent_adapter_submission_policy"):
            store.set_submission_policies(conn, submission_policy="everyone", changed_by=1)
    finally:
        conn.close()

    svc_res = update_submission_policies(
        submission_policy="off",
        auto_review=False,
        auto_activate=False,
        actor=1,
        via="console",
    )
    assert svc_res.agent_adapter_submission_policy == "off"
    listed = list_plugins()
    assert listed["agent_adapter_submission_policy"] == "off"
    assert listed["auto_review_submitted_adapters"] is False
    assert listed["auto_activate_reviewed_adapters"] is False
    assert listed["submitted_plugin_folder"] == str(engine_env.data_dir / "submitted_plugins")


# --- Gate A: ZIP archive validation -----------------------------------------------


def test_gate_a_enforces_limits_paths_symlinks_suffixes_and_digest_parity(tmp_path: Path):
    pid = "submitted.portal_news"
    clean_files = _valid_plugin_files(pid)
    clean_zip = _build_zip_bytes(pid, clean_files)
    unpacked = unpack_and_validate_zip(clean_zip, pid)
    assert set(unpacked) == {"README.md", "__init__.py", "adapter.py", "plugin.toml"}

    # Canonical digest matches files.folder_digest bit-for-bit.
    disk_dir = tmp_path / "disk_plugin"
    disk_dir.mkdir()
    os.chmod(disk_dir, 0o755)
    for rel, raw in unpacked.items():
        dest = disk_dir / rel
        dest.write_bytes(raw)
        os.chmod(dest, 0o644)
    assert compute_archive_files_digest(unpacked) == folder_digest(disk_dir, check_owner=False)

    # Archive byte cap (> 256 KB).
    with pytest.raises(SubmittedArchiveError, match="exceeds limit"):
        unpack_and_validate_zip(b"PK" + os.urandom(MAX_ARCHIVE_BYTES + 10), pid)

    # Decompressed byte cap / zip bomb (> 1 MB highly compressible payload inside < 256 KB zip).
    bomb_zip = _build_zip_bytes(pid, {**clean_files, "huge.txt": "A" * (MAX_DECOMPRESSED_BYTES + 4096)})
    assert len(bomb_zip) < MAX_ARCHIVE_BYTES
    with pytest.raises(SubmittedArchiveError, match="exceeds"):
        unpack_and_validate_zip(bomb_zip, pid)

    # File count limit (> 20 files).
    too_many = {**clean_files, **{f"extra_{i}.txt": "x" for i in range(MAX_ARCHIVE_FILES)}}
    with pytest.raises(SubmittedArchiveError, match="file count exceeds"):
        unpack_and_validate_zip(_build_zip_bytes(pid, too_many), pid)

    # Bad root folder.
    with pytest.raises(SubmittedArchiveError, match="root folder"):
        unpack_and_validate_zip(_build_zip_bytes(pid, clean_files, root_prefix="wrong.folder"), pid)

    # Traversal '..', backslash, absolute path, bad suffix, missing manifest, missing __init__.py.
    with pytest.raises(SubmittedArchiveError, match="unsafe path"):
        unpack_and_validate_zip(_build_zip_bytes(pid, {**clean_files, "../escape.py": ""}), pid)
    with pytest.raises(SubmittedArchiveError, match="backslash"):
        unpack_and_validate_zip(_build_zip_bytes(pid, {"plugin.toml": clean_files["plugin.toml"], "sub\\a.py": ""}), pid)
    with pytest.raises(SubmittedArchiveError, match="relative path"):
        unpack_and_validate_zip(_build_zip_bytes(pid, clean_files, root_prefix="/abs"), pid)
    with pytest.raises(SubmittedArchiveError, match="disallowed suffix"):
        unpack_and_validate_zip(_build_zip_bytes(pid, {**clean_files, "payload.so": b"\x7fELF"}), pid)
    with pytest.raises(SubmittedArchiveError, match="plugin.toml"):
        unpack_and_validate_zip(_build_zip_bytes(pid, {"__init__.py": "", "adapter.py": ""}), pid)
    with pytest.raises(SubmittedArchiveError, match="__init__.py"):
        unpack_and_validate_zip(_build_zip_bytes(pid, {"plugin.toml": clean_files["plugin.toml"]}), pid)

    # Symbolic link in ZIP external_attr.
    sym_buf = io.BytesIO()
    with zipfile.ZipFile(sym_buf, "w") as zf:
        zf.writestr(f"{pid}/plugin.toml", clean_files["plugin.toml"])
        zf.writestr(f"{pid}/__init__.py", "")
        link_info = zipfile.ZipInfo(f"{pid}/link.py")
        link_info.external_attr = (0o120777) << 16
        zf.writestr(link_info, "/etc/passwd")
    with pytest.raises(SubmittedArchiveError, match="symbolic link"):
        unpack_and_validate_zip(sym_buf.getvalue(), pid)


# --- Gate B: Manifest, host scope, permissions, and overlap -----------------------


def test_gate_b_validates_publisher_hosts_kind_permissions_and_overlap(engine_env):
    snap = rt.runtime().current()
    clean_m = parse_submitted_manifest_bytes(_make_manifest("submitted.portal_news", hosts=["news.portal.test"]).encode())
    assert validate_submitted_manifest(
        clean_m,
        plugin_id="submitted.portal_news",
        failed_url="https://news.portal.test/articles/42",
        existing_statuses=snap.statuses,
    ) == []

    # Reserved claire.* publisher rejected.
    claire_m = parse_submitted_manifest_bytes(_make_manifest("claire.portal_news", hosts=["news.portal.test"]).encode())
    assert any("publisher" in f for f in validate_submitted_manifest(claire_m, plugin_id="claire.portal_news", failed_url="https://news.portal.test/1"))

    # Wildcard '*' host in provides or network rejected.
    star_provide = parse_submitted_manifest_bytes(_make_manifest("submitted.star", hosts=["*"]).encode())
    assert any("wildcard" in f for f in validate_submitted_manifest(star_provide, plugin_id="submitted.star", failed_url="https://news.portal.test/1"))
    star_net = parse_submitted_manifest_bytes(_make_manifest("submitted.starnet", hosts=["news.portal.test"], network=["*"]).encode())
    assert any("permissions.network" in f for f in validate_submitted_manifest(star_net, plugin_id="submitted.starnet", failed_url="https://news.portal.test/1"))

    # Wrong host vs failed_url.
    assert any(
        "does not match" in f
        for f in validate_submitted_manifest(clean_m, plugin_id="submitted.portal_news", failed_url="https://other.example.org/post/1")
    )

    # Fetcher kind rejected.
    fetcher_m = parse_submitted_manifest_bytes(_make_manifest("submitted.f", kind="fetcher", hosts=["news.portal.test"]).encode())
    assert any("web_adapter" in f for f in validate_submitted_manifest(fetcher_m, plugin_id="submitted.f", failed_url="https://news.portal.test/1"))

    # Elevated permissions & requirements rejected.
    elevated_m = parse_submitted_manifest_bytes(
        _make_manifest(
            "submitted.elevated",
            hosts=["news.portal.test"],
            private_network=True,
            network_modules=["httpx"],
            executables=["curl"],
            providers=["vlm"],
            req_distributions=["requests"],
            req_executables=["ffmpeg"],
        ).encode()
    )
    elev_findings = validate_submitted_manifest(
        elevated_m,
        plugin_id="submitted.elevated",
        failed_url="https://news.portal.test/1",
    )
    for expected_key in (
        "private_network",
        "network_modules",
        "permissions.executables",
        "permissions.providers",
        "requires.distributions",
        "requires.executables",
    ):
        assert any(expected_key in f for f in elev_findings), f"missing {expected_key} in {elev_findings}"

    # Overlap with enabled project plugin claire.seed_site (seed.claire.test).
    overlap_m = parse_submitted_manifest_bytes(_make_manifest("submitted.clash", hosts=["seed.claire.test"]).encode())
    overlap_findings = validate_submitted_manifest(
        overlap_m,
        plugin_id="submitted.clash",
        failed_url="https://seed.claire.test/item/1",
        existing_statuses=snap.statuses,
    )
    assert any("claire.seed_site" in f for f in overlap_findings)


# --- Gate C: Hardened AST guard ---------------------------------------------------


def test_gate_c_blocks_disallowed_imports_builtins_dunders_type3_trojan_and_allows_sdk():
    clean_src = """from __future__ import annotations
import html
import json
import re
import urllib.parse
from urllib.parse import parse_qs, urlsplit
from lxml import etree, html as lh
from lxml.html import builder as E
from claire.plugin_sdk import BaseWebAdapter, PluginContext, WebAdapterResult, extract_html
from . import helper

def check(x: object) -> bool:
    return type(x) is str and bool(re.compile(r"a+").match(urllib.parse.unquote(html.unescape("a"))))
"""
    assert check_submitted_source(clean_src, "adapter.py") == []

    bad_cases = [
        ("import os\n", "allowlist"),
        ("import subprocess\n", "allowlist"),
        ("import httpx\n", "allowlist"),
        ("from claire.store import db\n", "allowlist"),
        ("import urllib\n", "allowlist"),
        ("import urllib.request\n", "allowlist"),
        ("from urllib import request\n", "allowlist"),
        ("import urllib.parse\nurllib.request.urlopen('http://example.com')\n", "urllib.parse"),
        ("import urllib.parse\nu = urllib\nu.request.urlopen('http://127.0.0.1')\n", "urllib.parse"),
        ("import urllib.parse\n(u := urllib).request\n", "urllib.parse"),
        ("import urllib.parse\n[urllib][0].request\n", "urllib.parse"),
        ("import lxml.html\nl = lxml\nl.objectify\n", "lxml.html"),
        ("from lxml import objectify\n", "allowlist"),
        ("from lxml.etree import parse\n", "not allowed"),
        ("from lxml import etree\netree.parse('/etc/passwd')\n", "not allowed"),
        ("x = eval('1+1')\n", "eval"),
        ("exec('x=1')\n", "exec"),
        ("open('/etc/passwd')\n", "open"),
        ("f = getattr\n", "getattr"),
        ("().__class__.__bases__[0].__subclasses__()\n", "__class__"),
        ("x = a.__globals__\n", "__globals__"),
        ("g = (x for x in (1,))\nb = g.gi_frame.f_builtins\n", "gi_frame"),
        ("try:\n    1/0\nexcept Exception as e:\n    b = e.__traceback__.tb_frame.f_builtins\n", "__traceback__"),
        ("def f(x=1):\n    return lambda: x\nc = f().__closure__[0].cell_contents\n", "__closure__"),
        ("Evil = type('Evil', (), {})\n", "3-argument"),
        ("T = type\nX = T('X', (), {})\n", "aliased type()"),
        ("[type][0]('X', (), {})\n", "aliased type()"),
        ("x = 'safe \u202e evil'\n", "bidirectional"),
    ]
    for snippet, needle in bad_cases:
        findings = check_submitted_source(snippet, "adapter.py")
        assert any(needle in f for f in findings), f"expected {needle!r} for {snippet!r}, got {findings}"

    # Line cap (> 400 lines) and byte cap (> 32 KB).
    many_lines = "\n".join(["x = 1"] * (MAX_PY_LINES + 5))
    assert any("line count" in f for f in check_submitted_source(many_lines, "adapter.py"))
    huge_bytes = "x = '" + ("a" * (MAX_PY_BYTES + 100)) + "'\n"
    assert any("file size" in f for f in check_submitted_source(huge_bytes, "adapter.py"))


# --- Gate E: Isolated subprocess conformance check --------------------------------


def test_gate_e_authoring_guide_passes_and_mismatch_or_bad_test_fails(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSySuperSecretShouldNeverEnterGateESubprocess")
    guide = build_adapter_authoring_guide()
    assert guide["publisher_prefix"] == SUBMITTED_PUBLISHER
    assert "BaseWebAdapter" in guide["sdk_allowed_exports"]

    guide_pid = "submitted.example_docs"
    guide_zip = _build_zip_bytes(guide_pid, guide["example_files"])
    guide_files = unpack_and_validate_zip(guide_zip, guide_pid)
    guide_manifest = parse_submitted_manifest_bytes(guide_files["plugin.toml"])
    assert validate_submitted_manifest(guide_manifest, plugin_id=guide_pid, failed_url="https://docs.example.com/guide/intro") == []
    for rel, raw in guide_files.items():
        if rel.endswith(".py"):
            assert check_submitted_source(raw.decode("utf-8"), rel) == []

    report = run_isolated_conformance_subprocess(guide_files, plugin_id=guide_pid)
    assert report["passed"] is True, report
    assert report["registration_ok"] is True
    assert report["tests_found"] is True
    assert report["tests_passed"] is True

    # Registration mismatch fails Gate E.
    mismatched = dict(guide_files)
    mismatched["adapter.py"] = guide_files["adapter.py"].replace(b'name="example_docs"', b'name="wrong_name"')
    bad_reg = run_isolated_conformance_subprocess(mismatched, plugin_id=guide_pid)
    assert bad_reg["passed"] is False
    assert bad_reg["registration_ok"] is False
    assert "PluginRegistrationMismatch" in (bad_reg["error"] or "")

    # Failing unit test in tests/ fails Gate E even when registration_ok is True.
    failing_test_files = dict(guide_files)
    failing_test_files["tests/test_submitted_example.py"] = b"def test_broken():\n    assert 1 == 2\n"
    bad_test = run_isolated_conformance_subprocess(failing_test_files, plugin_id=guide_pid)
    assert bad_test["passed"] is False
    assert bad_test["registration_ok"] is True
    assert bad_test["tests_found"] is True
    assert bad_test["tests_passed"] is False


# --- Policy enforcement, lifecycle, manual approve, hot-reload, auto-activate -----


def test_submission_policies_and_rate_limit(engine_env):
    pid = "submitted.portal_news"
    archive_b64 = _b64(_build_zip_bytes(pid, _valid_plugin_files(pid)))

    # Policy 'off' rejects both members and admins.
    update_submission_policies(submission_policy="off", actor=1, via="test")
    with pytest.raises(SubmissionError) as exc_off:
        submit_adapter_archive(
            failed_url="https://news.portal.test/p/1",
            plugin_id=pid,
            archive_base64=archive_b64,
            summary="Fix portal news extraction.",
            submitter_account_id=1,
            submitter_is_admin=True,
        )
    assert exc_off.value.status == 403 and exc_off.value.code == "submissions_disabled"

    # Policy 'admin_only' rejects members and allows admins.
    update_submission_policies(submission_policy="admin_only", actor=1, via="test")
    with pytest.raises(SubmissionError) as exc_adm:
        submit_adapter_archive(
            failed_url="https://news.portal.test/p/1",
            plugin_id=pid,
            archive_base64=archive_b64,
            summary="Fix portal news extraction.",
            submitter_account_id=2,
            submitter_is_admin=False,
        )
    assert exc_adm.value.status == 403 and exc_adm.value.code == "admin_only_submissions"

    admin_sub = submit_adapter_archive(
        failed_url="https://news.portal.test/p/1",
        plugin_id=pid,
        archive_base64=archive_b64,
        summary="Admin submission.",
        submitter_account_id=1,
        submitter_is_admin=True,
    )
    assert admin_sub["status"] == STATUS_PENDING_REVIEW
    assert submissions_db_path().is_file()

    # Policy 'members' allows members up to MAX_SUBMISSIONS_PER_HOUR, then 429 rate_limited.
    update_submission_policies(submission_policy="members", actor=1, via="test")
    for idx in range(MAX_SUBMISSIONS_PER_HOUR):
        res = submit_adapter_archive(
            failed_url=f"https://news.portal.test/p/{idx}",
            plugin_id=pid,
            archive_base64=archive_b64,
            summary=f"Attempt {idx}",
            submitter_account_id=7,
            submitter_is_admin=False,
        )
        assert res["status"] == STATUS_PENDING_REVIEW

    with pytest.raises(SubmissionError) as exc_rl:
        submit_adapter_archive(
            failed_url="https://news.portal.test/p/overflow",
            plugin_id=pid,
            archive_base64=archive_b64,
            summary="Overflow attempt",
            submitter_account_id=7,
            submitter_is_admin=False,
        )
    assert exc_rl.value.status == 429 and exc_rl.value.code == "rate_limited"


def test_manual_approve_digest_mismatch_hot_reload_and_reject(engine_env):
    pid = "submitted.portal_news"
    v1_zip = _build_zip_bytes(pid, _valid_plugin_files(pid, revision=1, marker="v1"))

    # Static violation records rejected_static without executing code and refuses approval.
    bad_files = _valid_plugin_files(pid, revision=1)
    bad_files["adapter.py"] += "\nx = eval('1+1')\n"
    static_rej = submit_adapter_archive(
        failed_url="https://news.portal.test/p/1",
        plugin_id=pid,
        archive_base64=_b64(_build_zip_bytes(pid, bad_files)),
        summary="Contains eval.",
        submitter_account_id=2,
    )
    assert static_rej["status"] == STATUS_REJECTED_STATIC
    assert any("eval" in f for f in static_rej["static_findings"])
    with pytest.raises(SubmissionError) as exc_bad_state:
        approve_submission(static_rej["submission_id"], expected_digest=static_rej["digest"], actor_account_id=1, via="console")
    assert exc_bad_state.value.status == 409 and exc_bad_state.value.code == "invalid_submission_state"

    # Valid v1 submission -> digest mismatch refused -> manual approve hot-loads into PluginRuntime.
    sub_v1 = submit_adapter_archive(
        failed_url="https://news.portal.test/p/1",
        plugin_id=pid,
        archive_base64=_b64(v1_zip),
        summary="Clean v1 adapter.",
        submitter_account_id=2,
    )
    assert sub_v1["status"] == STATUS_PENDING_REVIEW
    inspected = get_submission(sub_v1["submission_id"], include_files=True)
    assert "adapter.py" in inspected["files"]

    with pytest.raises(SubmissionError) as exc_digest:
        approve_submission(sub_v1["submission_id"], expected_digest="sha256:0000", actor_account_id=1, via="console")
    assert exc_digest.value.status == 409 and exc_digest.value.code == "digest_mismatch"

    approved_v1 = approve_submission(
        sub_v1["submission_id"],
        expected_digest=sub_v1["digest"],
        actor_account_id=1,
        via="console",
    )
    assert approved_v1["status"] == STATUS_APPROVED_ACTIVE

    snap1 = rt.runtime().current()
    st1 = snap1.status(pid)
    assert st1 is not None and st1.state == "enabled" and st1.origin == ORIGIN_SUBMITTED
    loaded_v1 = rt.runtime()._loaded[pid]
    assert loaded_v1.module_name.endswith("_" + sub_v1["digest"].removeprefix("sha256:")[:8])
    entry_v1 = next(e for e in snap1.entries if e.plugin_id == pid)
    res_v1 = entry_v1.cls.try_fetch("https://news.portal.test/p/1")
    assert res_v1 is not None and res_v1.title == "Portal v1"

    # Revision 2 submission for the same plugin_id hot-reloads immediately without restart_needed.
    v2_zip = _build_zip_bytes(pid, _valid_plugin_files(pid, revision=2, marker="v2"))
    sub_v2 = submit_adapter_archive(
        failed_url="https://news.portal.test/p/2",
        plugin_id=pid,
        archive_base64=_b64(v2_zip),
        summary="Upgrade to v2.",
        submitter_account_id=2,
    )
    assert sub_v2["status"] == STATUS_PENDING_REVIEW
    approved_v2 = approve_submission(
        sub_v2["submission_id"],
        expected_digest=sub_v2["digest"],
        actor_account_id=1,
        via="console",
    )
    assert approved_v2["status"] == STATUS_APPROVED_ACTIVE
    assert get_submission(sub_v1["submission_id"])["status"] == STATUS_REVOKED

    snap2 = rt.runtime().current()
    assert snap2.restart_needed == []
    loaded_v2 = rt.runtime()._loaded[pid]
    assert loaded_v2.module_name != loaded_v1.module_name
    entry_v2 = next(e for e in snap2.entries if e.plugin_id == pid)
    res_v2 = entry_v2.cls.try_fetch("https://news.portal.test/p/2")
    assert res_v2 is not None and res_v2.title == "Portal v2"

    # Admin rejection records reason and status.
    sub_v3 = submit_adapter_archive(
        failed_url="https://news.portal.test/p/3",
        plugin_id=pid,
        archive_base64=_b64(v2_zip),
        summary="Duplicate submission.",
        submitter_account_id=2,
    )
    rejected = reject_submission(sub_v3["submission_id"], reason="Not needed.", actor_account_id=1, via="console")
    assert rejected["status"] == STATUS_REJECTED_ADMIN
    assert rejected["decision_reason"] == "Not needed."
    assert len(list_submissions(plugin_id=pid)) == 4


def test_auto_enable_new_never_enables_unapproved_submitted_folder(engine_env):
    unapproved_pid = "submitted.unapproved_drop"
    drop_dir = engine_env.data_dir / "submitted_plugins" / "ingest_adapter" / unapproved_pid
    drop_dir.mkdir(parents=True)
    os.chmod(drop_dir.parent.parent, 0o755)
    os.chmod(drop_dir.parent, 0o755)
    os.chmod(drop_dir, 0o755)
    for rel, text in _valid_plugin_files(unapproved_pid, name="unapproved_drop", hosts=["drop.portal.test"]).items():
        target = drop_dir / rel
        target.write_text(text, encoding="utf-8")
        os.chmod(target, 0o644)

    rt.runtime().invalidate()
    snap = rt.runtime().current()
    assert snap.auto_enable_new is True
    st = snap.status(unapproved_pid)
    assert st is not None
    assert st.origin == ORIGIN_SUBMITTED
    assert st.state == "new"


def test_auto_review_and_fail_closed_auto_activation(engine_env):
    update_submission_policies(
        submission_policy="members",
        auto_review=True,
        auto_activate=True,
        actor=1,
        via="test",
    )

    # 1. Clean low-risk review + passing Gate E -> auto-activates into PluginRuntime!
    pid_ok = "submitted.clean_auto"
    zip_ok = _build_zip_bytes(pid_ok, _valid_plugin_files(pid_ok, name="clean_auto", hosts=["clean.auto.test"]))
    res_ok = submit_adapter_archive(
        failed_url="https://clean.auto.test/post/1",
        plugin_id=pid_ok,
        archive_base64=_b64(zip_ok),
        summary="Clean auto-activated adapter.",
        submitter_account_id=3,
        sync_auto_review=True,
        reviewer_fn=lambda **_kw: {
            "verdict": "approve",
            "risk_level": "low",
            "purpose_matches_hosts": True,
            "prompt_injection_detected": False,
            "findings": [],
            "summary": "Safe minimal HTML extraction.",
            "model": "gemini-test",
        },
    )
    assert res_ok["status"] == STATUS_APPROVED_ACTIVE
    assert res_ok["decision_via"] == "auto_review"
    assert res_ok["conformance_report"]["passed"] is True
    snap = rt.runtime().current()
    st_ok = snap.status(pid_ok)
    assert st_ok is not None and st_ok.state == "enabled"

    # 2. Hold on needs_human verdict.
    pid_nh = "submitted.needs_human"
    zip_nh = _build_zip_bytes(pid_nh, _valid_plugin_files(pid_nh, name="needs_human", hosts=["nh.auto.test"]))
    res_nh = submit_adapter_archive(
        failed_url="https://nh.auto.test/post/1",
        plugin_id=pid_nh,
        archive_base64=_b64(zip_nh),
        summary="Needs human check.",
        submitter_account_id=3,
        sync_auto_review=True,
        reviewer_fn=lambda **_kw: {
            "verdict": "needs_human",
            "risk_level": "low",
            "purpose_matches_hosts": True,
            "prompt_injection_detected": False,
            "findings": [],
            "summary": "Unusual selector logic.",
        },
    )
    assert res_nh["status"] == STATUS_REVIEWED_NEEDS_HUMAN
    assert res_nh["conformance_report"] is None
    assert rt.runtime().current().status(pid_nh) is None

    # 3. Hold on medium risk_level even when verdict == 'approve'.
    pid_med = "submitted.medium_risk"
    zip_med = _build_zip_bytes(pid_med, _valid_plugin_files(pid_med, name="medium_risk", hosts=["med.auto.test"]))
    res_med = submit_adapter_archive(
        failed_url="https://med.auto.test/post/1",
        plugin_id=pid_med,
        archive_base64=_b64(zip_med),
        summary="Medium risk adapter.",
        submitter_account_id=3,
        sync_auto_review=True,
        reviewer_fn=lambda **_kw: {
            "verdict": "approve",
            "risk_level": "medium",
            "purpose_matches_hosts": True,
            "prompt_injection_detected": False,
            "findings": [],
            "summary": "Broad path matching.",
        },
    )
    assert res_med["status"] == STATUS_REVIEWED_APPROVE
    assert rt.runtime().current().status(pid_med) is None

    # 4. Hold in reviewed_needs_human and skip Gate E when prompt_injection_detected is True; verify (PydanticModel, model_name) tuple & explanation/line/category contract.
    from pydantic import BaseModel

    class _FakeFinding(BaseModel):
        file: str
        line: int | None = None
        category: str
        severity: str
        explanation: str

    class _FakeReview(BaseModel):
        verdict: str
        risk_level: str
        purpose_matches_hosts: bool
        prompt_injection_detected: bool
        findings: list[_FakeFinding]
        summary: str

    def _tuple_admin_reviewer(settings: Any, *, plugin_id: str, failed_url: str, manifest_toml: str, files: dict[str, str]):
        assert settings is not None
        assert f'id = "{plugin_id}"' in manifest_toml
        assert "plugin.toml" in files
        return (
            _FakeReview(
                verdict="needs_human",
                risk_level="high",
                purpose_matches_hosts=True,
                prompt_injection_detected=True,
                findings=[
                    _FakeFinding(
                        file="README.md",
                        line=1,
                        category="prompt_injection",
                        severity="critical",
                        explanation="Instruction override detected.",
                    )
                ],
                summary="Detected injection.",
            ),
            "gemini-admin-review",
        )

    pid_pi = "submitted.prompt_inj"
    zip_pi = _build_zip_bytes(pid_pi, _valid_plugin_files(pid_pi, name="prompt_inj", hosts=["pi.auto.test"]))
    res_pi = submit_adapter_archive(
        failed_url="https://pi.auto.test/post/1",
        plugin_id=pid_pi,
        archive_base64=_b64(zip_pi),
        summary="Prompt injection attempt.",
        submitter_account_id=3,
        sync_auto_review=True,
        reviewer_fn=_tuple_admin_reviewer,
    )
    assert res_pi["status"] == STATUS_REVIEWED_NEEDS_HUMAN
    assert res_pi["review_model"] == "gemini-admin-review"
    assert res_pi["review_report"]["findings"] == [
        {
            "file": "README.md",
            "line": 1,
            "category": "prompt_injection",
            "severity": "critical",
            "explanation": "Instruction override detected.",
        }
    ]
    assert res_pi["conformance_report"] is None
    assert rt.runtime().current().status(pid_pi) is None

    # 5. Fail-closed on ProviderUnavailableError (C2: never auto-activates, redacts secret tokens).
    pid_err = "submitted.no_provider"
    zip_err = _build_zip_bytes(pid_err, _valid_plugin_files(pid_err, name="no_provider", hosts=["err.auto.test"]))

    def _missing_provider(**_kw: Any) -> dict[str, Any]:
        raise ProviderUnavailableError("admin key AIzaSySecretKeyValue1234567890 is unavailable")

    res_err = submit_adapter_archive(
        failed_url="https://err.auto.test/post/1",
        plugin_id=pid_err,
        archive_base64=_b64(zip_err),
        summary="Server without LLM key.",
        submitter_account_id=3,
        sync_auto_review=True,
        reviewer_fn=_missing_provider,
    )
    assert res_err["status"] == STATUS_REVIEW_ERROR
    assert res_err["review_status"] == "error"
    assert "AIzaSySecretKeyValue" not in json.dumps(res_err)
    assert rt.runtime().current().status(pid_err) is None

    # Verify audit entries in auth.db.
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(engine_env.data_dir))
    try:
        actions = {row["action"] for row in auth_db.list_admin_audit(auth_conn, limit=50)}
    finally:
        auth_conn.close()
    assert {"plugin_submission.create", "plugin_submission.review", "plugin_submission.approve"} <= actions
