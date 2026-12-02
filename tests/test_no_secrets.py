"""Stage A tests: no secret reaches the repo.

The rule "API key from env only" is otherwise enforced by having been careful,
which is not enforcement. This walks the files git would actually track and
fails on anything that looks like a credential.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# Patterns for real credentials, not for the word "key".
SECRET_PATTERNS = [
    ("Anthropic API key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI API key", re.compile(r"\bsk-[A-Za-z0-9]{32,}")),
    ("AWS access key id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("Private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY")),
    (
        "Assigned secret",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|password|passwd|token)\b\s*[:=]\s*"
            r"['\"][A-Za-z0-9_\-/+]{16,}['\"]"
        ),
    ),
]

TEXT_SUFFIXES = {
    ".py", ".toml", ".md", ".csv", ".txt", ".json", ".yml", ".yaml",
    ".cfg", ".ini", ".html", ".js", ".css", ".sh", ".example", "",
}


def tracked_files() -> list[Path]:
    """What git would commit: honours .gitignore, so work/ and corpus/pdf/
    are excluded exactly as they are in a real commit."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [ROOT / line for line in out.stdout.splitlines() if line.strip()]


@pytest.fixture(scope="module")
def files() -> list[Path]:
    found = tracked_files()
    assert found, "git ls-files returned nothing; is this a repository?"
    return found


def test_no_credentials_in_tracked_files(files):
    problems = []
    for path in files:
        if path.suffix.lower() not in TEXT_SUFFIXES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="strict")
        except (UnicodeDecodeError, OSError):
            continue
        for name, pattern in SECRET_PATTERNS:
            if match := pattern.search(text):
                rel = path.relative_to(ROOT)
                problems.append(f"{rel}: {name} near {match.group()[:12]}...")
    assert not problems, "possible secrets in tracked files:\n  " + "\n  ".join(problems)


def test_dotenv_is_ignored_and_never_tracked(files):
    assert ".env" in (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert not any(f.name == ".env" for f in files)


def test_dotenv_example_is_shipped_with_a_placeholder():
    example = ROOT / ".env.example"
    assert example.is_file(), "no .env.example for someone cloning this"
    text = example.read_text(encoding="utf-8")
    assert "ANTHROPIC_API_KEY" in text
    for _, pattern in SECRET_PATTERNS:
        assert not pattern.search(text), ".env.example contains a real-looking secret"


def test_defence_md_is_gitignored(files):
    """Interview prep stays local (plan.md section 6)."""
    assert "DEFENCE.md" in (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert not any(f.name == "DEFENCE.md" for f in files)


def test_corpus_pdfs_would_not_be_committed(files):
    assert not [f for f in files if f.suffix.lower() == ".pdf"]
