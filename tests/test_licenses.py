"""Only licence-safe code ships, and every shipped package is listed in
THIRD-PARTY-NOTICES.md.

Walks the runtime requirements and everything they pull in, reads each
package's licence from its metadata, and fails on GPL or AGPL (LGPL is
allowed only when listed below with a reason).
"""

from __future__ import annotations

import importlib.metadata as md
import re
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent

#: LGPL packages allowed, with the reason. Empty: none ship today.
LGPL_ALLOWED: dict[str, str] = {}
#: Packages whose metadata names no licence, with the licence checked by hand.
CHECKED_BY_HAND: dict[str, str] = {}


def _requirements() -> list[Requirement]:
    reqs = []
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            reqs.append(Requirement(line))
    return reqs


def _licence(dist: md.Distribution) -> str:
    meta = dist.metadata
    parts = [meta.get("License-Expression") or ""]
    parts += [c for c in (meta.get_all("Classifier") or []) if c.startswith("License ::")]
    short = (meta.get("License") or "").strip()
    if short and len(short) < 120:
        parts.append(short)
    return " | ".join(p for p in parts if p)


def _walk() -> dict[str, str]:
    seen: dict[str, str] = {}
    stack: list[tuple[str, set[str]]] = [(r.name, set(r.extras)) for r in _requirements()]
    while stack:
        name, extras = stack.pop()
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in seen:
            continue
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            continue  # an optional extra not installed on this platform
        seen[key] = _licence(dist)
        for raw in dist.requires or []:
            req = Requirement(raw)
            env = [{"extra": e} for e in (extras or {""})]
            if req.marker and not any(req.marker.evaluate(e) for e in env):
                continue
            stack.append((req.name, set(req.extras)))
    return seen


def test_no_copyleft_in_what_ships() -> None:
    bad = []
    for name, licence in _walk().items():
        text = licence.upper()
        if not licence and name not in CHECKED_BY_HAND:
            bad.append(f"{name}: no licence in its metadata")
        if "AGPL" in text or "AFFERO" in text:
            bad.append(f"{name}: {licence}")
        elif re.search(r"(?<!L)GPL|GNU GENERAL PUBLIC", text) and "LGPL" not in text and "LESSER" not in text:
            bad.append(f"{name}: {licence}")
        elif ("LGPL" in text or "LESSER" in text) and name not in LGPL_ALLOWED:
            bad.append(f"{name}: LGPL needs a reason in LGPL_ALLOWED")
    assert not bad, bad


def test_every_runtime_package_is_in_the_notices() -> None:
    notices = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8").lower()
    missing = [name for name in _walk() if name not in notices]
    assert not missing, f"add to THIRD-PARTY-NOTICES.md: {missing}"


def test_the_project_licence_is_apache() -> None:
    assert "Apache License" in (ROOT / "LICENSE").read_text(encoding="utf-8")
