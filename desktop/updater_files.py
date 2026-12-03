"""The files the desktop app's updater downloads, signed, for one system.

    python desktop/updater_files.py out

Run after desktop/build.sh and after any code signing (signing an installer
changes its bytes, which would break the updater's signature). It finds what
Tauri built under desktop/src-tauri/target, copies the update files to `out`
with the names the release uses, signs each with the updater key, and writes
`out/updater-<system>.json`, which the release workflow merges into the
release's `latest.json`:

    macOS     Project Athena.app packed as Project-Athena_<version>_<arch>.app.tar.gz
    Windows   the -setup.exe and the .msi, as they are
    Linux     the .AppImage (a .deb or .rpm belongs to the package manager)

The key comes from TAURI_SIGNING_PRIVATE_KEY (and TAURI_SIGNING_PRIVATE_KEY_PASSWORD).
Without it nothing is written: a build without the key is a build without updates.

    python desktop/updater_files.py --merge artifacts v1.2.3

merges every updater-*.json in `artifacts` into `artifacts/latest.json`, with
download links to the release's files, and removes the pieces.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_SLUG = "twrds/ProjectAthena"
BUNDLES = HERE / "src-tauri" / "target"


def release_name(name: str) -> str:
    """The name a file has in the release, the same rule as the workflow's collect step."""
    name = name.replace(" ", "-")
    if name.startswith(("project-athena_", "project-athena-")):
        name = "Project-Athena" + name[len("project-athena"):]
    return name


def newest(pattern: str) -> Path | None:
    found = sorted(BUNDLES.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return found[0] if found else None


def version() -> str:
    sys.path.insert(0, str(HERE.parent))
    from core import config

    return config.VERSION


def mac_arch(app: Path) -> str:
    binary = app / "Contents" / "MacOS" / "project-athena"
    try:
        archs = subprocess.run(["lipo", "-archs", str(binary)], capture_output=True, text=True, check=True).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        archs = [platform.machine()]
    arch = archs[0] if archs else platform.machine()
    return "aarch64" if arch in ("arm64", "aarch64") else "x86_64"


def pack_app(app: Path, out: Path, arch: str) -> Path:
    """The .app as a .tar.gz with the app folder at its top, as the updater unpacks it.
    Symbolic links stay links (the bundled Python.framework needs them)."""
    target = out / f"Project-Athena_{version()}_{arch}.app.tar.gz"
    with tarfile.open(target, "w:gz") as archive:
        archive.add(app, arcname=app.name)
    return target


def sign(file: Path) -> str:
    """The updater signature of a file (the text of the .sig Tauri's signer writes)."""
    npx = shutil.which("npx") or "npx"
    # The signer runs in desktop/ (where Tauri's CLI is), so it gets the whole path.
    file = file.resolve()
    subprocess.run([npx, "--no-install", "tauri", "signer", "sign", str(file)], cwd=HERE, check=True)
    sig = file.with_name(file.name + ".sig")
    text = sig.read_text(encoding="utf-8").strip()
    sig.unlink()
    return text


def collect(out: Path) -> dict[str, dict[str, str]]:
    """{platform key: {"file", "signature"}} for this system's update files."""
    files: dict[str, Path] = {}
    if sys.platform == "darwin":
        app = newest("**/bundle/macos/Project Athena.app")
        if app is None:
            raise SystemExit("No Project Athena.app under desktop/src-tauri/target. Build it first.")
        arch = mac_arch(app)
        packed = pack_app(app, out, arch)
        files[f"darwin-{arch}"] = packed
        files[f"darwin-{arch}-app"] = packed
    elif sys.platform == "win32":
        setup = newest("**/bundle/nsis/*-setup.exe")
        msi = newest("**/bundle/msi/*.msi")
        if setup is None:
            raise SystemExit("No -setup.exe under desktop/src-tauri/target. Build it first.")
        copy = out / release_name(setup.name)
        shutil.copy2(setup, copy)
        files["windows-x86_64"] = copy
        files["windows-x86_64-nsis"] = copy
        if msi is not None:
            copy_msi = out / release_name(msi.name)
            shutil.copy2(msi, copy_msi)
            files["windows-x86_64-msi"] = copy_msi
    else:
        image = newest("**/bundle/appimage/*.AppImage")
        if image is None:
            raise SystemExit("No .AppImage under desktop/src-tauri/target. Build it first.")
        copy = out / release_name(image.name)
        shutil.copy2(image, copy)
        arch = "aarch64" if platform.machine() in ("arm64", "aarch64") else "x86_64"
        files[f"linux-{arch}"] = copy
        files[f"linux-{arch}-appimage"] = copy
    signatures: dict[Path, str] = {}
    out_map: dict[str, dict[str, str]] = {}
    for key, file in files.items():
        if file not in signatures:
            signatures[file] = sign(file)
        out_map[key] = {"file": file.name, "signature": signatures[file]}
    return out_map


def merge(folder: Path, tag: str, *, notes: str = "", when: str | None = None) -> dict[str, object] | None:
    """latest.json for the updater, from each system's piece. None when no system signed anything."""
    import datetime as dt

    platforms: dict[str, dict[str, str]] = {}
    for piece in sorted(folder.glob("updater-*.json")):
        for key, item in json.loads(piece.read_text(encoding="utf-8")).items():
            platforms[key] = {"signature": item["signature"],
                              "url": f"https://github.com/{REPO_SLUG}/releases/download/{tag}/{item['file']}"}
        piece.unlink()
    if not platforms:
        return None
    latest = {"version": tag.lstrip("v"), "notes": notes or f"Project Athena {tag.lstrip('v')}",
              "pub_date": when or dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "platforms": platforms}
    (folder / "latest.json").write_text(json.dumps(latest, indent=2), encoding="utf-8")
    return latest


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "--merge":
        latest = merge(Path(argv[2]), argv[3])
        print("latest.json: " + (", ".join(latest["platforms"]) if latest else "nothing signed, no updates in this release"))
        return 0
    if len(argv) != 2:
        print(__doc__)
        return 2
    if not os.environ.get("TAURI_SIGNING_PRIVATE_KEY"):
        print("No TAURI_SIGNING_PRIVATE_KEY: no update files (this build cannot update itself).")
        return 0
    out = Path(argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    found = collect(out)
    system = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")
    (out / f"updater-{system}.json").write_text(json.dumps(found, indent=2), encoding="utf-8")
    for key, item in found.items():
        print(f"{key}: {item['file']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
