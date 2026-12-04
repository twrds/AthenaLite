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
    assert CAPS["workspace"]["permissions"] == ["notification:default", "allow-saved", "allow-set-lock", "allow-pending-share",
                                                "allow-finish-share", "allow-update-app"]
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
    assert listed == handled == {"saved", "check", "sign_in", "remember_computer", "set_lock", "forget", "open", "pending_link",
                                 "pending_share", "finish_share", "update_app"}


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


APPLE = APP / "gen" / "apple"
ANDROID_MAIN = APP / "gen" / "android" / "app" / "src" / "main"


def _yaml_target(name: str) -> str:
    spec = (APPLE / "project.yml").read_text(encoding="utf-8")
    return re.search(rf"^  {name}:\n(.*?)(?=^  \S|\Z)", spec, re.M | re.S).group(1)


def test_iphone_share_extension_is_embedded_and_shares_the_app_group() -> None:
    """Stage 6: the Share extension and the app read the same App Group, the inbox share.rs reads."""
    share_rs = (APP / "src" / "share.rs").read_text(encoding="utf-8")
    group = re.search(r'APP_GROUP: &str = "([^"]+)"', share_rs).group(1)
    assert group == "group.app.athenalite.mobile"
    app, ext = _yaml_target("project-athena-mobile_iOS"), _yaml_target("ShareExtension")
    assert "- target: ShareExtension" in app
    assert "type: app-extension" in ext and "com.apple.share-services" in ext
    assert "PRODUCT_BUNDLE_IDENTIFIER: app.athenalite.mobile.share" in ext
    for target in (app, ext):
        assert f"com.apple.security.application-groups: [{group}]" in target
    for path in ("project-athena-mobile_iOS/project-athena-mobile_iOS.entitlements", "ShareExtension/ShareExtension.entitlements"):
        assert plistlib.loads((APPLE / path).read_bytes())["com.apple.security.application-groups"] == [group], path
    swift = (APPLE / "ShareExtension" / "ShareViewController.swift").read_text(encoding="utf-8")
    assert f'appGroup = "{group}"' in swift
    assert 'inboxName = "share-inbox"' in swift and 'manifestName = "share.json"' in swift
    assert '"projectathena://share"' in swift


def test_iphone_share_extension_takes_text_links_photos_and_files() -> None:
    info = plistlib.loads((APPLE / "ShareExtension" / "Info.plist").read_bytes())
    rule = info["NSExtension"]["NSExtensionAttributes"]["NSExtensionActivationRule"]
    assert rule == {
        "NSExtensionActivationSupportsText": True,
        "NSExtensionActivationSupportsWebURLWithMaxCount": 1,
        "NSExtensionActivationSupportsImageWithMaxCount": 10,
        "NSExtensionActivationSupportsMovieWithMaxCount": 10,
        "NSExtensionActivationSupportsFileWithMaxCount": 10,
    }
    assert info["CFBundleDisplayName"] == "Project Athena"


def test_the_share_extension_version_matches_the_app() -> None:
    """App Store Connect refuses an extension whose version differs from its app's."""
    conf = json.loads((APP / "tauri.conf.json").read_text(encoding="utf-8"))
    info = plistlib.loads((APPLE / "ShareExtension" / "Info.plist").read_bytes())
    assert info["CFBundleShortVersionString"] == info["CFBundleVersion"] == conf["version"]
    assert f"CFBundleShortVersionString: {conf['version']}" in _yaml_target("ShareExtension")


def test_the_share_extension_writes_the_manifest_last() -> None:
    """share.rs treats a folder without share.json as still being written, on both phones."""
    swift = (APPLE / "ShareExtension" / "ShareViewController.swift").read_text(encoding="utf-8")
    assert swift.index("copyFile(provider") < swift.index("appendingPathComponent(manifestName)")
    kotlin = (ANDROID_MAIN / "java" / "app" / "athenalite" / "mobile" / "ShareInbox.kt").read_text(encoding="utf-8")
    assert '"share-inbox"' in kotlin and '"share.json"' in kotlin and '"projectathena://share"' in kotlin


def test_android_takes_shares_of_anything() -> None:
    manifest = (ANDROID_MAIN / "AndroidManifest.xml").read_text(encoding="utf-8")
    for action in ("android.intent.action.SEND", "android.intent.action.SEND_MULTIPLE"):
        assert f'<action android:name="{action}"' in manifest, action
    assert 'android:mimeType="*/*"' in manifest
    main = (ANDROID_MAIN / "java" / "app" / "athenalite" / "mobile" / "MainActivity.kt").read_text(encoding="utf-8")
    assert main.count("ShareInbox.take(") == 2


# Stage 7: the keyboard, and updating the app.


def test_the_iphone_keyboard_has_no_form_bar() -> None:
    """The web view's bar with up, down and a check mark above the keyboard is removed at start."""
    lib = (APP / "src" / "lib.rs").read_text(encoding="utf-8")
    setup = lib.split(".setup(|app|", 1)[1]
    assert "keyboard::hide_form_bar(&window);" in setup
    keyboard = (APP / "src" / "keyboard.rs").read_text(encoding="utf-8")
    assert "sel!(inputAccessoryView)" in keyboard and "std::ptr::null_mut()" in keyboard
    assert '#[cfg(target_os = "ios")]' in keyboard


def test_android_updates_only_from_the_apps_own_cache() -> None:
    manifest = (ANDROID_MAIN / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert '<uses-permission android:name="android.permission.REQUEST_INSTALL_PACKAGES" />' in manifest
    plugin = (ANDROID_MAIN / "java" / "app" / "athenalite" / "mobile" / "InstallPlugin.kt").read_text(encoding="utf-8")
    assert "@TauriPlugin" in plugin and "fun install(invoke: Invoke)" in plugin
    assert "activity.cacheDir.canonicalPath" in plugin, "only the update the app downloaded"
    assert "canRequestPackageInstalls()" in plugin and "ACTION_MANAGE_UNKNOWN_APP_SOURCES" in plugin
    lib = (APP / "src" / "lib.rs").read_text(encoding="utf-8")
    assert 'register_android_plugin("app.athenalite.mobile", "InstallPlugin")' in lib
    update = (APP / "src" / "update.rs").read_text(encoding="utf-8")
    assert '"/api/devices/app.apk"' in update.replace("{url}", "") and "x-athena-sha256" in update


def test_the_android_release_is_signed_from_the_environment_or_a_file_not_in_git() -> None:
    gradle = (APP / "gen" / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    for name in ("ANDROID_KEYSTORE_PATH", "ANDROID_KEYSTORE_PASSWORD", "ANDROID_KEY_ALIAS", "ANDROID_KEY_PASSWORD"):
        assert f'"{name}"' in gradle, name
    ignored = (APP / "gen" / "android" / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {"keystore.properties", "*.jks", "*.keystore", "/tauri.settings.gradle"} <= set(ignored)
    tracked = subprocess.run(["git", "ls-files", "mobile"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert not [f for f in tracked if f.endswith((".jks", ".keystore", "keystore.properties"))]


def test_the_release_builds_the_signed_apk_and_sends_iphone_to_testflight() -> None:
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    assert set(jobs["release"]["needs"]) == {"build", "android", "iphone"}
    android = "\n".join(str(step.get("run", "")) for step in jobs["android"]["steps"])
    assert "Project-Athena_${APP_VERSION}_android.apk" in android
    assert "apksigner" in android and "verify" in android
    assert "secrets.ANDROID_KEYSTORE" in jobs["android"]["env"]["HAVE_ANDROID_SIGNING"]
    for job, flag in (("android", "HAVE_ANDROID_SIGNING"), ("iphone", "HAVE_TESTFLIGHT")):
        for step in jobs[job]["steps"]:
            assert flag in str(step.get("if", "")), f"{job}: every step waits for its secrets"
    iphone = "\n".join(str(step.get("run", "")) for step in jobs["iphone"]["steps"])
    assert "--export-method app-store-connect" in iphone and 'bundleVersion' in iphone and '$GITHUB_RUN_NUMBER' in iphone
    assert "xcrun altool --upload-app" in iphone
    from src import phoneapp

    assert phoneapp.android_name("0.9.2") == "Project-Athena_0.9.2_android.apk", "the name the computer looks for"


def test_testflight_asks_no_export_questions() -> None:
    plist = plistlib.loads((APPLE / "project-athena-mobile_iOS" / "Info.plist").read_bytes())
    assert plist["ITSAppUsesNonExemptEncryption"] is False
    assert "ITSAppUsesNonExemptEncryption: false" in (APPLE / "project.yml").read_text(encoding="utf-8")


def test_android_pads_the_page_for_the_keyboard() -> None:
    """Edge to edge, Android does not make the page shorter for the keyboard; MainActivity does."""
    main = (ANDROID_MAIN / "java" / "app" / "athenalite" / "mobile" / "MainActivity.kt").read_text(encoding="utf-8")
    assert "setOnApplyWindowInsetsListener" in main and "WindowInsetsCompat.Type.ime()" in main
    assert main.index("enableEdgeToEdge()") < main.index("setOnApplyWindowInsetsListener")


def test_the_iphone_icons_have_no_alpha_channel() -> None:
    """App Store Connect refuses an app icon with an alpha channel, even a fully opaque one."""
    from PIL import Image

    icons = sorted((APP / "gen" / "apple" / "Assets.xcassets" / "AppIcon.appiconset").glob("*.png"))
    assert icons
    for path in icons:
        with Image.open(path) as image:
            assert image.mode == "RGB", f"{path.name} is {image.mode}"
