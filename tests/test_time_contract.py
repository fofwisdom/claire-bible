"""Contract of the time forms (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md TR8, unit TL8).

One function in each language makes each time form: Python ``claire.core.timefmt``, the sidecar ``log.ts``, the browser ``ClaireTime`` (``time.js``).
This test refuses the calls that give a clock time without an offset or a second log line form, and a time zone setting of the project (TD1).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PYTHON_ROOTS = (ROOT / "src", ROOT / "ops")
PYTHON_ALLOWED = {ROOT / "src/claire/core/timefmt.py"}

SIDECAR_SRC = ROOT / "sidecar/fedify/src"
SIDECAR_ALLOWED = {SIDECAR_SRC / "log.ts"}

BROWSER_ROOTS = (ROOT / "src/bible/static/js", ROOT / "src/bible/templates", ROOT / "src/claire/api/templates")
BROWSER_ALLOWED = {ROOT / "src/bible/static/js/time.js"}
# Static prototypes are design sketches that the maintainer opens, not pages of the server.
BROWSER_SKIP_PARTS = ("vendor", "prototype")


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _python_files() -> list[Path]:
    files: list[Path] = []
    for base in PYTHON_ROOTS:
        files.extend(p for p in base.rglob("*.py") if "__pycache__" not in p.parts and p not in PYTHON_ALLOWED)
    return sorted(files)


def _call_name(node: ast.Call) -> str:
    func = node.func
    parts: list[str] = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if isinstance(func, ast.Name):
        parts.append(func.id)
    return ".".join(reversed(parts))


def _python_findings(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    findings: list[str] = []
    if "%(asctime)s" in text:
        findings.append(f"{_rel(path)}: '%(asctime)s' outside claire.core.timefmt (use UtcFormatter)")
    tree = ast.parse(text, filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        last = name.rsplit(".", 1)[-1]
        has_tz_kw = any(k.arg == "tz" for k in node.keywords)
        where = f"{_rel(path)}:{node.lineno}"
        if last == "localtime" and name.endswith("time.localtime"):
            findings.append(f"{where}: time.localtime() gives the local clock")
        elif last == "now" and "datetime" in name and not node.args and not has_tz_kw:
            findings.append(f"{where}: datetime.now() without a zone")
        elif last == "fromtimestamp" and len(node.args) < 2 and not has_tz_kw:
            findings.append(f"{where}: fromtimestamp() without a zone")
        elif last in ("utcnow", "utcfromtimestamp"):
            findings.append(f"{where}: {last}() gives a time without a zone")
        elif last == "astimezone" and not node.args and not node.keywords:
            findings.append(f"{where}: astimezone() without an argument uses the local zone")
        elif name.endswith("time.strftime") and len(node.args) < 2:
            findings.append(f"{where}: time.strftime() without a time tuple uses the local clock")
        elif name.endswith("logging.basicConfig"):
            findings.append(f"{where}: logging.basicConfig (use claire.core.timefmt.configure_process_logging)")
        elif last == "RotatingFileHandler":
            findings.append(f"{where}: RotatingFileHandler (size rule; use claire.core.log_paths.daily_log_handler)")
    return findings


def test_python_writes_no_clock_time_without_an_offset() -> None:
    findings: list[str] = []
    for path in _python_files():
        findings.extend(_python_findings(path))
    assert not findings, "\n".join(findings)


SIDECAR_REFUSED = (
    (re.compile(r"\bconsole\.(log|info|warn|error|debug)\("), "console output (use log.ts)"),
    (re.compile(r"toISOString\(\)\s*\.\s*(slice|substr|substring|split)\("), "a cut of toISOString() (a date without a zone)"),
)


def test_sidecar_logs_only_through_log_ts() -> None:
    findings: list[str] = []
    for path in sorted(SIDECAR_SRC.rglob("*.ts")):
        if path in SIDECAR_ALLOWED:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for pattern, why in SIDECAR_REFUSED:
                if pattern.search(line):
                    findings.append(f"{_rel(path)}:{number}: {why}")
    assert not findings, "\n".join(findings)


BROWSER_REFUSED = (
    (re.compile(r"toLocaleDateString\(|toLocaleTimeString\("), "a date format outside ClaireTime"),
    (re.compile(r"Date\([^()]*(\([^()]*\)[^()]*)*\)\s*\)?\s*\.toLocaleString\("), "a date format outside ClaireTime"),
    (re.compile(r"Intl\.DateTimeFormat\b|Intl\.RelativeTimeFormat\b"), "a date format outside ClaireTime"),
    (re.compile(r"toISOString\(\)\s*\.\s*(slice|substr|substring|split)\("), "a cut of toISOString() (a UTC date without a mark)"),
    (re.compile(r"\.get(Hours|Minutes|Seconds)\(\)"), "a clock time made by hand"),
)


def _browser_files() -> list[Path]:
    files: list[Path] = []
    for base in BROWSER_ROOTS:
        for pattern in ("*.js", "*.html"):
            files.extend(p for p in base.rglob(pattern) if p not in BROWSER_ALLOWED and not any(part in BROWSER_SKIP_PARTS for part in p.relative_to(base).parts) and not p.name.endswith(".min.js"))
    return sorted(files)


def test_browser_formats_times_only_through_claire_time() -> None:
    findings: list[str] = []
    for path in _browser_files():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for pattern, why in BROWSER_REFUSED:
                if pattern.search(line):
                    findings.append(f"{_rel(path)}:{number}: {why}")
    assert not findings, "\n".join(findings)


def _compose_files() -> list[Path]:
    files = sorted(ROOT.glob("docker-compose*.yml"))
    files.extend(sorted((ROOT / "ops/dev/devnet").glob("*.yml")))
    return files


def test_project_has_no_time_zone_setting() -> None:
    findings: list[str] = []
    for path in _compose_files():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if "${TZ" in line:
                findings.append(f"{_rel(path)}:{number}: Compose reads TZ from the env file")
            elif stripped.startswith("TZ:") and stripped != 'TZ: "UTC"':
                findings.append(f"{_rel(path)}:{number}: TZ must be the fixed text \"UTC\"")
    for path in sorted(ROOT.glob(".env*.example")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if re.match(r"^\s*(export\s+)?TZ\s*=", line):
                findings.append(f"{_rel(path)}:{number}: the template sets TZ")
    assert not findings, "\n".join(findings)


def _service_blocks(text: str) -> dict[str, str]:
    """The text of each service of a Compose file (two spaces of indent under ``services:``)."""
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    inside = False
    for line in text.splitlines():
        if line.startswith("services:"):
            inside = True
            continue
        if inside and line and not line.startswith(" "):
            inside = False
            current = None
        if not inside:
            continue
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            current = match.group(1)
            blocks[current] = []
        elif current is not None:
            blocks[current].append(line)
    return {name: "\n".join(lines) for name, lines in blocks.items()}


def test_each_compose_service_runs_in_utc() -> None:
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    shared = text.split("services:", 1)[0]
    assert 'TZ: "UTC"' in shared.split("x-claire-service", 1)[0], "x-claire-environment does not set TZ=UTC"
    missing = [name for name, block in _service_blocks(text).items() if 'TZ: "UTC"' not in block and "*claire-service" not in block and "*claire-environment" not in block]
    assert not missing, f"docker-compose.yml: services without TZ=UTC: {missing}"
