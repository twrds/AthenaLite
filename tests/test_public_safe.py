"""Nothing private may reach the public repository.

Checks every file git would publish (tracked, plus untracked files that are
not ignored) for:

- words listed as private: read from `.private/forbidden.txt` (one per line,
  never committed) and from the environment variable `ATHENA_LITE_FORBIDDEN`
  (comma separated; a repository secret in CI). The words themselves are
  never written in this file;
- email addresses outside example and test domains;
- key and token patterns;
- home-folder paths with a real user name;
- private key blocks.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_PARTS = {".git", "node_modules", "venv", ".venv", ".private", ".claude", "__pycache__"}
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".icns", ".webp", ".woff", ".woff2", ".db"}

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
SAFE_EMAIL_DOMAINS = re.compile(r"(^|\.)(example|test|invalid|localhost)$|^example\.(com|org|net)$|^users\.noreply\.github\.com$")
#: Retina image names (icon_32x32@2x.png) look like addresses and are not.
IMAGE_SCALE = re.compile(r"^\dx(-\d+)?\.(png|jpe?g|webp)$")
SECRETS = [
    re.compile(r"sk-[A-Za-z0-9_-]{24,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"GOCSPX-[A-Za-z0-9_-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"xox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN (RSA |EC |OPENSSH |)PRIVATE KEY-----"),
]
HOME_PATH = re.compile(r"(?:/Users/|/home/|[A-Za-z]:\\\\?Users\\\\?)([A-Za-z0-9._-]+)")
SAFE_USERS = {"you", "me", "name", "example", "user", "username", "someone", "shared", "runner", "runneradmin", "public"}


def published_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=ROOT, capture_output=True, check=True,
        ).stdout.decode("utf-8")
        names = [n for n in out.split("\0") if n]
        files = [ROOT / n for n in names]
    except (OSError, subprocess.CalledProcessError):
        files = [p for p in ROOT.rglob("*") if p.is_file()]
    return [
        f for f in files
        if f.is_file() and not (set(f.relative_to(ROOT).parts) & SKIP_PARTS) and f.suffix.lower() not in BINARY
    ]


def forbidden_words() -> list[str]:
    words: list[str] = []
    private = ROOT / ".private" / "forbidden.txt"
    if private.is_file():
        words += [line.strip() for line in private.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]
    words += [w.strip() for w in os.environ.get("ATHENA_LITE_FORBIDDEN", "").split(",") if w.strip()]
    return sorted({w.lower() for w in words})


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return ""


def test_there_are_files_to_check() -> None:
    names = {p.relative_to(ROOT).as_posix() for p in published_files()}
    assert "app.py" in names and "README.md" in names


def test_private_folder_is_never_published() -> None:
    assert not any(".private" in p.parts for p in published_files())
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".private/" in ignore


def test_no_private_words() -> None:
    words = forbidden_words()
    hits = []
    for path in published_files():
        lowered = _text(path).lower()
        for word in words:
            if re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", lowered):
                hits.append(f"{path.relative_to(ROOT)}: a private word")
    assert not hits, hits


def test_no_real_email_addresses() -> None:
    hits = []
    for path in published_files():
        for match in EMAIL.finditer(_text(path)):
            domain = match.group(1).lower()
            if not SAFE_EMAIL_DOMAINS.search(domain) and not IMAGE_SCALE.match(domain):
                hits.append(f"{path.relative_to(ROOT)}: {match.group(0)}")
    assert not hits, hits


def test_no_keys_or_tokens() -> None:
    hits = []
    for path in published_files():
        text = _text(path)
        for pattern in SECRETS:
            if pattern.search(text):
                hits.append(f"{path.relative_to(ROOT)}: {pattern.pattern}")
    assert not hits, hits


def test_no_real_home_paths() -> None:
    hits = []
    for path in published_files():
        for match in HOME_PATH.finditer(_text(path)):
            if match.group(1).lower() not in SAFE_USERS:
                hits.append(f"{path.relative_to(ROOT)}: {match.group(0)}")
    assert not hits, hits


def test_the_checks_catch_things() -> None:
    # Samples are built from parts so this file does not trip its own checks.
    sample_domain = "gm" + "ail.com"
    assert EMAIL.search("write to someone@" + sample_domain)
    assert not SAFE_EMAIL_DOMAINS.search(sample_domain)
    assert SAFE_EMAIL_DOMAINS.search("nordvik.example")
    assert any(p.search("ghp_" + "a" * 36) for p in SECRETS)
    match = HOME_PATH.search("/Us" + "ers/realperson/Documents")
    assert match and match.group(1) == "realperson"
