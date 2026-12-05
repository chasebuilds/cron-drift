"""Repo hygiene: no em dash anywhere in text files."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EM_DASH = chr(0x2014)
TEXT = {".py", ".md", ".toml", ".yml", ".yaml", ".txt", ".html", ".json", ".jsonl", ".csv", ".xml", ".cfg", ".ini", ""}
SKIP_DIRS = {"venv", ".venv", "env", "build", "dist", "__pycache__", "node_modules"}


def _files():
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        parts = p.relative_to(ROOT).parts[:-1]
        if any(x in SKIP_DIRS or x.endswith(".egg-info") for x in parts):
            continue
        if any(x.startswith(".") and x != ".github" for x in parts):
            continue
        if p.suffix.lower() in TEXT or p.name.startswith("."):
            yield p


def test_scan_finds_files():
    names = {p.name for p in _files()}
    assert {"README.md", "pyproject.toml", "ci.yml", "cli.py"} <= names


def test_no_em_dash():
    bad = []
    for p in _files():
        text = p.read_text(encoding="utf-8", errors="ignore")
        if EM_DASH in text:
            bad.append(str(p.relative_to(ROOT)))
    assert bad == []


def test_gitattributes_and_ci_present():
    ga = (ROOT / ".gitattributes").read_text()
    assert "* text=auto eol=lf" in ga and "*.png binary" in ga
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "contents: read" in ci and "windows-latest" in ci and '"3.11"' in ci
