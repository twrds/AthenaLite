"""The release workflow and the desktop build's settings: tags only, tests
first, a smoke test of every frozen backend, a draft release, signing only
when its secrets exist, and one version for everything."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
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
    assert set(test["strategy"]["matrix"]["os"]) == {"ubuntu-latest", "macos-15", "windows-latest"}
    runs = _runs(test)
    for command in ("ruff check .", "python -m pytest -q", "python -m core.egress", "node tests/run-browser-tests.mjs"):
        assert command in runs, command
    assert '"$GITHUB_REF_NAME" != "v$VERSION"' in runs
    assert jobs["build"]["needs"] == jobs["android"]["needs"] == jobs["iphone"]["needs"] == "test"
    assert jobs["release"]["needs"] == ["build", "android", "iphone"]


def test_every_system_builds_and_smoke_tests_its_backend() -> None:
    build = _workflow()["jobs"]["build"]
    systems = {entry["name"]: entry for entry in build["strategy"]["matrix"]["include"]}
    assert set(systems) == {"macos", "windows", "linux"}
    assert systems["windows"]["backend"].endswith("project-athena-backend.exe")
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
    assert '.join("project-athena")' in shell, "Linux: the same folder name as core/config.py"
    spec = (ROOT / "desktop" / "project-athena.spec").read_text(encoding="utf-8")
    assert 'name="project-athena-backend"' in spec and '"project-athena-backend"' in shell


# Updates in the desktop app.


def _updater_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("updater_files", ROOT / "desktop" / "updater_files.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_app_checks_updates_against_its_own_key_and_the_release() -> None:
    from src import updates

    conf = json.loads((ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text())
    updater = conf["plugins"]["updater"]
    assert updater["endpoints"] == [updates.UPDATER_URLS[0]], "the backend's guard checks the same address"
    assert updater["pubkey"].startswith("dW50cnVzdGVk"), "a minisign public key, base64"
    assert updater["windows"] == {"installMode": "passive"}
    assert 'tauri-plugin-updater = "2"' in (ROOT / "desktop" / "src-tauri" / "Cargo.toml").read_text()
    assert not (ROOT / "desktop" / "updater.key").exists(), "the private key never sits in the repository"


def test_update_files_are_signed_after_all_signing_and_merged_into_latest_json() -> None:
    build = _workflow()["jobs"]["build"]
    names = [step.get("name", "") for step in _steps(build)]
    at = names.index("Update files")
    assert at > max(i for i, n in enumerate(names) if n.startswith("Optional:")), "after code signing"
    assert at < names.index("Collect the installers")
    step = _steps(build)[at]
    assert step["run"] == "python desktop/updater_files.py out"
    assert step["env"]["TAURI_SIGNING_PRIVATE_KEY"] == "${{ secrets.TAURI_SIGNING_PRIVATE_KEY }}"
    release = _runs(_workflow()["jobs"]["release"])
    assert 'python3 desktop/updater_files.py --merge artifacts "$GITHUB_REF_NAME"' in release
    assert release.index("--merge") < release.index("sha256sum"), "latest.json is in the checksums too"


def test_latest_json_links_each_system_to_its_signed_file(tmp_path) -> None:
    module = _updater_module()
    (tmp_path / "updater-macos.json").write_text(json.dumps({
        "darwin-aarch64": {"file": "Project-Athena_0.2.0_aarch64.app.tar.gz", "signature": "sig-mac"}}))
    (tmp_path / "updater-windows.json").write_text(json.dumps({
        "windows-x86_64": {"file": "Project-Athena_0.2.0_x64-setup.exe", "signature": "sig-win"},
        "windows-x86_64-msi": {"file": "Project-Athena_0.2.0_x64_en-US.msi", "signature": "sig-msi"}}))
    latest = module.merge(tmp_path, "v0.2.0", when="2026-11-28T12:00:00Z")
    assert latest["version"] == "0.2.0" and latest["pub_date"] == "2026-11-28T12:00:00Z"
    assert latest["platforms"]["darwin-aarch64"] == {
        "signature": "sig-mac", "url": "https://github.com/twrds/ProjectAthena/releases/download/v0.2.0/Project-Athena_0.2.0_aarch64.app.tar.gz"}
    assert latest["platforms"]["windows-x86_64-msi"]["url"].endswith("/v0.2.0/Project-Athena_0.2.0_x64_en-US.msi")
    assert json.loads((tmp_path / "latest.json").read_text()) == latest
    assert not list(tmp_path.glob("updater-*.json")), "the pieces are not released"
    assert module.merge(tmp_path, "v0.2.1") is None, "no signed files, no latest.json"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra rights on Windows; the app is only packed on macOS")
def test_update_file_names_match_the_installers_and_the_app_keeps_its_links(tmp_path, monkeypatch) -> None:
    import tarfile

    module = _updater_module()
    assert module.release_name("Project Athena_0.2.0_x64-setup.exe") == "Project-Athena_0.2.0_x64-setup.exe"
    assert module.release_name("project-athena_0.2.0_amd64.AppImage") == "Project-Athena_0.2.0_amd64.AppImage"
    app = tmp_path / "Project Athena.app"
    (app / "Contents" / "Resources" / "Python.framework" / "Versions" / "3.12").mkdir(parents=True)
    (app / "Contents" / "Resources" / "Python.framework" / "Versions" / "Current").symlink_to("3.12")
    monkeypatch.setattr(module, "version", lambda: "0.2.0")
    packed = module.pack_app(app, tmp_path, "aarch64")
    assert packed.name == "Project-Athena_0.2.0_aarch64.app.tar.gz"
    with tarfile.open(packed) as archive:
        names = archive.getnames()
        link = archive.getmember("Project Athena.app/Contents/Resources/Python.framework/Versions/Current")
    assert names[0] == "Project Athena.app", "the app folder is at the top, as the updater unpacks it"
    assert link.issym() and link.linkname == "3.12"


def test_without_the_key_a_build_makes_no_update_files(tmp_path, monkeypatch, capsys) -> None:
    module = _updater_module()
    monkeypatch.delenv("TAURI_SIGNING_PRIVATE_KEY", raising=False)
    assert module.main(["updater_files.py", str(tmp_path / "out")]) == 0
    assert not (tmp_path / "out").exists()
    assert "No TAURI_SIGNING_PRIVATE_KEY" in capsys.readouterr().out


def test_the_frozen_backend_uses_utf8_mode_with_the_option_pyinstaller_documents() -> None:
    spec = (ROOT / "desktop" / "project-athena.spec").read_text(encoding="utf-8")
    assert '[("X utf8", None, "OPTION")]' in spec, "the documented spelling; X utf8_mode=1 is ignored"
    assert "utf8_mode=1\", None" not in spec


def test_update_files_are_signed_by_their_whole_path(tmp_path, monkeypatch) -> None:
    module = _updater_module()
    seen: list[list[str]] = []

    def fake_run(args, cwd, check):
        seen.append(args)
        Path(args[-1] + ".sig").write_text("sig\n", encoding="utf-8")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "file.bin").write_bytes(b"x")
    assert module.sign(Path("out") / "file.bin") == "sig"
    assert Path(seen[0][-1]).is_absolute(), "the signer runs in desktop/, so a relative path would miss the file"


def test_testflight_builds_carry_a_build_number_apple_accepts_on_the_app_and_its_extension() -> None:
    """Apple takes at most three numbers in CFBundleVersion (tauri's --build-number makes 0.9.4.N), and
    the Share extension must carry the app's own."""
    jobs = _workflow()["jobs"]
    run = "\n".join(str(s.get("run", "")) for s in _steps(jobs["iphone"]))
    assert "ios build -- --export-method app-store-connect --ci --config" in run and "--build-number \"" not in run
    assert '/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $GITHUB_RUN_NUMBER" src-tauri/gen/apple/ShareExtension/Info.plist' in run
    assert '\\"bundleVersion\\":\\"$GITHUB_RUN_NUMBER\\"' in run
    assert run.index("PlistBuddy") < run.index("tauri ios build")


def test_testflight_builds_with_an_sdk_app_store_connect_accepts() -> None:
    """App Store Connect refuses apps built with an iOS SDK older than 26 (Xcode 16 makes 18.5)."""
    job = _workflow()["jobs"]["iphone"]
    assert job["runs-on"] == "macos-26"
    steps = _steps(job)
    names = [s.get("name", "") for s in steps]
    pick = steps[names.index("Use the newest Xcode on the runner")]
    assert 'sudo xcode-select -s "$newest"' in pick["run"] and "-lt 26" in pick["run"]
    build = next(i for i, s in enumerate(steps) if "tauri ios build" in str(s.get("run", "")))
    assert names.index("Use the newest Xcode on the runner") < build
