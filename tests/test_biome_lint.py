"""Frontend static lint contract: Biome configuration, GritQL plugins, and codebase checks."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BIOME_CONFIG = REPO_ROOT / "biome.json"
PLUGIN_DIR = REPO_ROOT / "ops" / "lint" / "biome"

EXPECTED_PLUGINS = (
    "no-innerhtml-empty.grit",
    "no-fetch-importance.grit",
    "no-eval-docwrite.grit",
    "no-legacy-error-var-css.grit",
    "no-legacy-error-var-js.grit",
    "no-oklch-neutral-mix.grit",
    "no-claire-switch-class.grit",
)


def _find_biome() -> str | None:
    local_bin = REPO_ROOT / ".tools" / "biome"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return str(local_bin)
    return shutil.which("biome")


def _write_temp_biome_config(tmp_path: Path) -> Path:
    cfg = json.loads(BIOME_CONFIG.read_text(encoding="utf-8"))
    cfg["vcs"] = {"enabled": False}
    cfg["files"] = {"ignoreUnknown": True, "includes": ["**/*.js", "**/*.css"]}
    cfg["plugins"] = [str((REPO_ROOT / p).resolve()) for p in cfg.get("plugins", [])]
    out = tmp_path / "biome.json"
    out.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return tmp_path


def _run_biome(biome: str, args: list[str], cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run([biome, *args], cwd=cwd, capture_output=True, text=True, timeout=60)


def test_biome_config_and_plugins_present() -> None:
    assert BIOME_CONFIG.is_file()
    cfg = json.loads(BIOME_CONFIG.read_text(encoding="utf-8"))
    assert cfg["formatter"]["enabled"] is False
    includes = cfg["files"]["includes"]
    assert "src/bible/static/js/**/*.js" in includes
    assert "src/bible/static/css/**/*.css" in includes
    assert "!src/bible/static/vendor/**" in includes
    assert "!src/bible/static/docs/**" in includes

    configured_plugins = {Path(p).name for p in cfg["plugins"]}
    for name in EXPECTED_PLUGINS:
        plugin_path = PLUGIN_DIR / name
        assert plugin_path.is_file(), f"Missing GritQL plugin: {plugin_path}"
        assert name in configured_plugins, f"Plugin not registered in biome.json: {name}"


def test_biome_install_script_and_dockerfile_versions_match() -> None:
    install_sh = REPO_ROOT / "scripts" / "install_biome.sh"
    assert install_sh.is_file()
    assert os.access(install_sh, os.X_OK), "scripts/install_biome.sh must be executable"
    install_text = install_sh.read_text(encoding="utf-8")
    dockerfile_text = (REPO_ROOT / "ops" / "dev" / "toolbox.Dockerfile").read_text(encoding="utf-8")

    m_sh = re.search(r'BIOME_VERSION="([^"]+)"', install_text)
    m_df = re.search(r"ARG BIOME_VERSION=([^\s]+)", dockerfile_text)
    assert m_sh and m_df
    assert m_sh.group(1) == m_df.group(1)
    assert ".tools/" in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_theme_css_color_scheme_and_forced_colors() -> None:
    theme_css = (REPO_ROOT / "src" / "bible" / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    assert "color-scheme:light dark" in theme_css or "color-scheme: light dark" in theme_css
    assert '[data-color-scheme="light"]' in theme_css
    assert '[data-color-scheme="dark"]' in theme_css
    assert "@media (forced-colors: active)" in theme_css
    assert "ButtonBorder" in theme_css
    assert "CanvasText" in theme_css
    assert "Highlight" in theme_css


@pytest.mark.parametrize(
    ("filename", "content", "expected_snippet"),
    [
        ("bad_innerhtml_dq.js", 'const el = document.getElementById("x"); el.innerHTML = "";\n', "replaceChildren()"),
        ("bad_innerhtml_sq.js", "const el = document.getElementById('x'); el.innerHTML = '';\n", "replaceChildren()"),
        ("bad_fetch_importance.js", 'fetch("/api/test", { method: "GET", importance: "high" });\n', "priority"),
        ("bad_eval.js", 'const v = eval("1 + 1");\n', "eval()"),
        ("bad_docwrite.js", 'document.write("<p>bad</p>");\n', "document.write()"),
        ("bad_error_var.js", 'const s = "color: var(--error);";\n', "var(--danger)"),
        ("bad_error_var_tpl.js", "const s = `color: var(--error);`;\n", "var(--danger)"),
        ("bad_claire_switch_str.js", 'el.className = "claire-switch";\n', "claire-switch"),
        ("bad_claire_switch_tpl.js", 'const html = `<input class="claire-switch" type="checkbox">`;\n', "claire-switch"),
        ("bad_error_var.css", ".err { color: var(--error); }\n", "var(--danger)"),
        ("bad_oklch_mix.css", ".mix { background: color-mix(in oklch, #fff 50%, #000); }\n", "color-mix(in oklch"),
    ],
)
def test_biome_grit_plugins_reject_negative_samples(tmp_path: Path, filename: str, content: str, expected_snippet: str) -> None:
    biome = _find_biome()
    if biome is None:
        pytest.skip("biome is not installed")
    cfg_dir = _write_temp_biome_config(tmp_path)
    sample = tmp_path / filename
    sample.write_text(content, encoding="utf-8")

    result = _run_biome(biome, ["lint", "--config-path", str(cfg_dir), str(sample)], cwd=tmp_path)
    combined = result.stdout + result.stderr
    assert result.returncode != 0, f"Expected failure for {filename}, got rc=0:\n{combined}"
    assert expected_snippet in combined, f"Expected {expected_snippet!r} in output for {filename}:\n{combined}"


def test_biome_grit_plugins_allow_positive_samples(tmp_path: Path) -> None:
    biome = _find_biome()
    if biome is None:
        pytest.skip("biome is not installed")
    cfg_dir = _write_temp_biome_config(tmp_path)

    good_js = tmp_path / "good.js"
    good_js.write_text(
        "// Comment mentioning claire-switch and var(--error) and eval('x') should be ignored.\n"
        'const el = document.getElementById("x");\n'
        "el.replaceChildren();\n"
        'fetch("/api/test", { method: "GET", priority: "high" });\n'
        'const color = "var(--danger)";\n'
        'const toggle = \'<input type="checkbox" switch>\';\n',
        encoding="utf-8",
    )
    good_css = tmp_path / "good.css"
    good_css.write_text(
        ".ok { color: var(--danger); background: color-mix(in srgb, #fff 50%, #000); }\n",
        encoding="utf-8",
    )

    result = _run_biome(biome, ["lint", "--config-path", str(cfg_dir), str(good_js), str(good_css)], cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_biome_lint_passes_on_static_assets() -> None:
    biome = _find_biome()
    if biome is None:
        pytest.skip("biome is not installed")

    reader_js = REPO_ROOT / "src" / "bible" / "static" / "js" / "reader.js"
    reader_has_legacy_empty_innerhtml = bool(re.search(r"innerHTML\s*=\s*(''|\"\")", reader_js.read_text(encoding="utf-8")))

    if reader_has_legacy_empty_innerhtml:
        js_files = sorted(str(p.relative_to(REPO_ROOT)) for p in (REPO_ROOT / "src" / "bible" / "static" / "js").rglob("*.js") if p != reader_js)
        targets = [*js_files, "src/bible/static/css"]
    else:
        targets = ["src/bible/static/js", "src/bible/static/css"]

    result = _run_biome(biome, ["lint", "--max-diagnostics=none", *targets], cwd=REPO_ROOT)
    assert result.returncode == 0, result.stdout + result.stderr
