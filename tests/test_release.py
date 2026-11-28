"""The release workflow and the desktop build's settings: tags only, tests
first, a smoke test of every frozen backend, a draft release, signing only
when its secrets exist, and one version for everything."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from core import config

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"


def _workflow() -> dict:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # YAML 1.1 reads the key `on` as True.
    data["on"] = data.pop(True, data.get("on"))
    return data


def _steps(job: dict) -> list[dict]:
    return job.get("steps") or []


def _runs(job: dict) -> str:
    return "\n".join(str(step.get("run") or "") for step in _steps(job))


def test_it_runs_only_for_version_tags() -> None:
    assert _workflow()["on"] == {"push": {"tags": ["v*"]}}


def test_tests_come_first_and_the_tag_must_match_the_version() -> None:
    jobs = _workflow()["jobs"]
    test = jobs["test"]
    assert set(test["strategy"]["matrix"]["os"]) == {"ubuntu-latest", "macos-latest", "windows-latest"}
    runs = _runs(test)
    for command in ("ruff check .", "python -m pytest -q", "python -m core.egress", "node tests/run-browser-tests.mjs"):
        assert command in runs, command
    assert '"$GITHUB_REF_NAME" != "v$VERSION"' in runs
    assert jobs["build"]["needs"] == "test" and jobs["release"]["needs"] == "build"


def test_every_system_builds_and_smoke_tests_its_backend() -> None:
    build = _workflow()["jobs"]["build"]
    systems = {entry["name"]: entry for entry in build["strategy"]["matrix"]["include"]}
    assert set(systems) == {"macos", "windows", "linux"}
    assert systems["windows"]["backend"].endswith("athena-lite-backend.exe")
    assert "nsis" in systems["windows"]["tauri_args"] and "msi" in systems["windows"]["tauri_args"]
    assert "appimage" in systems["linux"]["tauri_args"] and "deb" in systems["linux"]["tauri_args"]
    names = [step.get("name") for step in _steps(build)]
    order = [names.index(n) for n in ("Build the backend", "Smoke-test the backend", "Build the app and installers")]
    assert order == sorted(order), "the backend is smoke-tested before it is packaged"
    runs = _runs(build)
    # The same commands as a local build.
    assert "bash desktop/build.sh backend" in runs and "bash desktop/build.sh app" in runs
    assert 'python desktop/smoke_backend.py "${{ matrix.backend }}"' in runs
    assert "pyinstaller==" in runs


def test_signing_is_optional_and_needs_its_secrets() -> None:
    build = _workflow()["jobs"]["build"]
    signing = [step for step in _steps(build) if "sign" in str(step.get("name", "")).lower()]
    assert len(signing) == 2
    for step in signing:
        assert step["name"].startswith("Optional:")
        assert re.search(r"env\.HAVE_(APPLE|WINDOWS)_SIGNING == 'true'", step["if"])
    assert build["env"]["HAVE_APPLE_SIGNING"] == "${{ secrets.APPLE_CERTIFICATE_P12 != '' }}"


def test_the_release_is_a_draft_with_checksums() -> None:
    release = _workflow()["jobs"]["release"]
    assert release["permissions"] == {"contents": "write"}
    publish = [step for step in _steps(release) if str(step.get("uses", "")).startswith("softprops/action-gh-release")]
    assert publish and publish[0]["with"]["draft"] is True
    assert "sha256sum" in _runs(release)
    assert _workflow()["permissions"] == {"contents": "read"}, "only the release job may write"


def test_one_version_for_the_desktop_app() -> None:
    conf = json.loads((ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    assert "version" not in conf, "desktop/build.sh passes core/config.py's version"
    assert conf["productName"] == config.APP_NAME
    assert conf["identifier"] == "app.athenalite.desktop"
    assert conf["app"]["windows"] == [], "the shell opens its window once the backend is ready"
    cargo = (ROOT / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
    assert 'version = "0.0.0"' in cargo
    build = (ROOT / "desktop" / "build.sh").read_text(encoding="utf-8")
    assert "from core import config; print(config.VERSION)" in build and '--config "{\\"version\\":\\"$VERSION\\"}"' in build


def test_the_window_may_do_nothing_beyond_tauri_defaults() -> None:
    capability = json.loads((ROOT / "desktop" / "src-tauri" / "capabilities" / "default.json").read_text(encoding="utf-8"))
    assert capability["permissions"] == ["core:default"]
    entitlements = (ROOT / "desktop" / "src-tauri" / "entitlements.plist").read_text(encoding="utf-8")
    keys = re.findall(r"<key>([^<]+)</key>", entitlements)
    assert "com.apple.security.app-sandbox" not in keys
    body = entitlements.split("<dict>", 1)[1]
    for key in keys:
        before = body.split(f"<key>{key}</key>", 1)[0].rstrip()
        assert before.endswith("-->"), f"{key} needs a comment saying why"


def test_the_shell_and_backend_agree_on_the_ready_line_and_data_folder() -> None:
    from src import desktop

    shell = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert f'"{desktop.READY}"' in shell and f'"{desktop.RUNNING}"' in shell
    assert '"ATHENA_LITE_DESKTOP", "1"' in shell and "ATHENA_LITE_DATA_DIR" in shell
    assert '.join("Application Support").join(APP_NAME)' in shell and f'const APP_NAME: &str = "{config.APP_NAME}"' in shell
    assert '.join("athena-lite")' in shell, "Linux: the same folder name as core/config.py"
    spec = (ROOT / "desktop" / "athena-lite.spec").read_text(encoding="utf-8")
    assert 'name="athena-lite-backend"' in spec and '"athena-lite-backend"' in shell
