"""The phone app (mobile/, docs/PLAN-mobile.md stages 4 to 7): what the computer's pages may ask the
app for, what the app may reach, its version against the computer's, and licence-safe Rust crates."""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from core import config
from src import remote

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "mobile" / "src-tauri"
CAPS = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (APP / "capabilities").glob("*.json")}


def _parts(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("-")[0].split("."))


def test_the_capabilities_are_the_four_known_ones() -> None:
    assert set(CAPS) == {"screens", "screens-mobile", "workspace", "workspace-mobile"}


def test_the_computers_pages_cannot_reach_the_key_or_sign_in() -> None:
    """The pages come from the computer through the relay on 127.0.0.1. They may ring the phone and
    change the app lock, never sign in, forget, open another computer or check an address."""
    for name in ("workspace", "workspace-mobile"):
        cap = CAPS[name]
        assert cap["remote"]["urls"] == ["http://127.0.0.1:*"], name
        assert cap["windows"] == ["main"]
    assert CAPS["workspace"]["permissions"] == ["notification:default", "allow-saved", "allow-set-lock"]
    assert CAPS["workspace-mobile"]["permissions"] == ["haptics:allow-impact-feedback", "biometric:allow-authenticate"]
    allowed = set(CAPS["workspace"]["permissions"]) | set(CAPS["workspace-mobile"]["permissions"])
    for command in ("allow-sign-in", "allow-forget", "allow-open", "allow-check", "allow-remember-computer", "allow-pending-link", "core:default", "deep-link:default"):
        assert command not in allowed, command


def test_the_apps_own_screens_are_local_only() -> None:
    for name in ("screens", "screens-mobile"):
        assert "remote" not in CAPS[name], name
    assert {"allow-sign-in", "allow-forget", "allow-open", "allow-check"} <= set(CAPS["screens"]["permissions"])


def test_every_command_has_a_permission_and_nothing_more() -> None:
    build = (APP / "build.rs").read_text(encoding="utf-8")
    listed = set(re.findall(r'"([a-z_]+)"', build.split("commands(", 1)[1].split(")", 1)[0]))
    lib = (APP / "src" / "lib.rs").read_text(encoding="utf-8")
    handled = set(re.search(r"generate_handler!\[([^\]]+)\]", lib).group(1).replace(" ", "").split(","))
    assert listed == handled == {"saved", "check", "sign_in", "remember_computer", "set_lock", "forget", "open", "pending_link"}


def test_the_app_and_the_computer_agree_on_versions() -> None:
    conf = json.loads((APP / "tauri.conf.json").read_text(encoding="utf-8"))
    lib = (APP / "src" / "lib.rs").read_text(encoding="utf-8")
    min_computer = re.search(r'MIN_COMPUTER: &str = "([0-9.]+)"', lib).group(1)
    assert _parts(conf["version"]) >= _parts(config.MIN_APP)
    assert _parts(config.VERSION) >= _parts(min_computer)
    cargo = (APP / "Cargo.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "([0-9.]+)"', cargo, re.M).group(1) == conf["version"]


def test_the_qr_link_scheme_is_the_apps() -> None:
    conf = json.loads((APP / "tauri.conf.json").read_text(encoding="utf-8"))
    assert conf["plugins"]["deep-link"]["mobile"][0]["scheme"] == [remote.APP_SCHEME]
    assert "projectathena:" in (ROOT / "mobile" / "ui" / "app.js").read_text(encoding="utf-8")
    link = remote.connect_link("https://mini.tail1234.ts.net", "481516")
    assert link.startswith(f"{remote.APP_SCHEME}://connect?")


def test_the_apps_screens_load_nothing_from_outside() -> None:
    conf = json.loads((APP / "tauri.conf.json").read_text(encoding="utf-8"))
    csp = conf["app"]["security"]["csp"]
    assert "http:" not in csp.replace("http://ipc.localhost", "")
    assert "https:" not in csp
    for path in (ROOT / "mobile" / "ui").iterdir():
        if path.suffix in {".html", ".js", ".css"}:
            assert not re.search(r"https?://(?!ipc\.localhost)", path.read_text(encoding="utf-8")), path.name


def test_iphone_settings_allow_only_the_local_network() -> None:
    plist = plistlib.loads((APP / "Info.ios.plist").read_bytes())
    ats = plist["NSAppTransportSecurity"]
    assert ats == {"NSAllowsLocalNetworking": True}
    for key in ("NSFaceIDUsageDescription", "NSCameraUsageDescription", "NSPhotoLibraryUsageDescription"):
        assert plist[key] and "—" not in plist[key], key


def test_the_relay_keeps_the_page_away_from_the_key() -> None:
    relay = (APP / "src" / "relay.rs").read_text(encoding="utf-8")
    assert '127.0.0.1", 0' in relay
    assert "HttpOnly; SameSite=Lax" in relay
    for header in ('"cookie"', '"authorization"', '"origin"', '"host"'):
        assert header in relay.split("fn kept_upstream", 1)[1].split("fn kept_downstream", 1)[0]
    assert '"set-cookie"' in relay.split("fn kept_downstream", 1)[1].split("pub fn with_bridge", 1)[0]


@pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo is not installed")
def test_no_copyleft_rust_crates() -> None:
    # The tests run with a made-up HOME; rustup and cargo keep their toolchains in the real one.
    try:
        import pwd

        real_home = pwd.getpwuid(os.getuid()).pw_dir
    except ImportError:  # Windows: USERPROFILE stays the real one
        real_home = os.environ.get("USERPROFILE", "")
    env = {**os.environ, "CARGO_HOME": os.environ.get("CARGO_HOME", f"{real_home}/.cargo"),
           "RUSTUP_HOME": os.environ.get("RUSTUP_HOME", f"{real_home}/.rustup")}
    try:
        out = subprocess.run(
            ["cargo", "metadata", "--format-version", "1", "--locked", "--offline"],
            cwd=APP, capture_output=True, check=True, timeout=120, env=env,
        ).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        pytest.skip("cargo could not read the crates offline")
    bad = []
    for package in json.loads(out)["packages"]:
        licence = (package.get("license") or "").upper()
        if not licence:
            bad.append(f"{package['name']}: no licence")
            continue
        options = [o.strip(" ()") for o in re.split(r"\s+OR\s+|/", licence)]
        if all(re.search(r"GPL|AFFERO", o) for o in options):
            bad.append(f"{package['name']}: {licence}")
    assert not bad, bad


def test_android_allows_plain_http_only_to_the_relay() -> None:
    main = APP / "gen" / "android" / "app" / "src" / "main"
    manifest = (main / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert 'android:networkSecurityConfig="@xml/network_security_config"' in manifest
    config = (main / "res" / "xml" / "network_security_config.xml").read_text(encoding="utf-8")
    assert '<base-config cleartextTrafficPermitted="false" />' in config
    assert re.findall(r"<domain[^>]*>([^<]+)</domain>", config) == ["127.0.0.1"]


def test_no_apple_team_id_in_the_xcode_project() -> None:
    """`tauri ios build` writes APPLE_DEVELOPMENT_TEAM into the project; it is the builder's own and stays out."""
    project = (APP / "gen" / "apple" / "project-athena-mobile.xcodeproj" / "project.pbxproj").read_text(encoding="utf-8")
    assert "DEVELOPMENT_TEAM" not in project
    assert "DEVELOPMENT_TEAM" not in (APP / "gen" / "apple" / "project.yml").read_text(encoding="utf-8")
