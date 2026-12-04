# The Project Athena phone app

The app for iPhone and Android. It holds only its own screens (`ui/`: Connect, Sign in, Can't reach,
An update is needed, Locked). After sign-in it shows the computer's own pages through a small relay on
the phone (`src-tauri/src/relay.rs`), so the phone layout always matches the computer's version. How
and why: `docs/PLAN-mobile.md`, stage 5.

It needs Project Athena 0.9.0 or later on the computer, with Settings, Other devices turned on.

## What you need

- Node 20 or newer, and Rust (`rustup`).
- iPhone: Xcode, an Apple developer account signed in to Xcode (Settings, Accounts), and the Rust
  targets `rustup target add aarch64-apple-ios aarch64-apple-ios-sim`.
- Android: a JDK 17, the Android SDK with its NDK, and the Rust targets
  `rustup target add aarch64-linux-android armv7-linux-androideabi i686-linux-android x86_64-linux-android`.
  `ANDROID_HOME` and `NDK_HOME` point at the SDK and the NDK.

```bash
cd mobile
npm install
```

## iPhone

In the simulator:

```bash
npm run tauri ios build -- --target aarch64-sim --debug
```

On your own iPhone (connected with a cable, Developer Mode on in Settings, Privacy & Security). Your team
ID is under Membership on developer.apple.com. The first signed build registers the app's ID,
`app.athenalite.mobile`, with your account.

```bash
APPLE_DEVELOPMENT_TEAM=<your team ID> npm run tauri ios build -- --export-method debugging
xcrun devicectl list devices
xcrun devicectl device install app --device <the iPhone's identifier> "src-tauri/gen/apple/build/arm64/Project Athena.ipa"
```

If the install says "This provisioning profile cannot be installed on this device", the phone is not
in your team's profile yet: `tauri ios build` builds for any iPhone, so Xcode does not add a new one.
Let Xcode sign once for that phone, which registers it and fetches a new profile, then build again:

```bash
cd src-tauri/gen/apple && xcodebuild -allowProvisioningUpdates -project project-athena-mobile.xcodeproj -scheme project-athena-mobile_iOS -destination id=<the iPhone's identifier> DEVELOPMENT_TEAM=<your team ID> build
```

That build itself stops at the Rust step, which is expected: only the signing matters here. The same run
registers the Share extension (`app.athenalite.mobile.share`) and the App Group `group.app.athenalite.mobile`
that it shares with the app, so run it once after updating to a version with sharing, even on a phone that
already had the app.

Opening the Xcode project and pressing Run does not work on its own: Xcode's build step talks to the
Tauri command line, which `tauri ios build` or `tauri ios dev` starts.

If a build stops with "Directory not empty", remove the last build's app and build again:
`rm -rf "src-tauri/gen/apple/build/arm64-sim/Project Athena.app" "src-tauri/gen/apple/build/arm64/Project Athena.app"`.

## Android

The first time, `npm run tauri android init` makes `src-tauri/gen/android` (it is kept in the
repository, with `res/xml/network_security_config.xml`, which allows plain http only to the phone's
own loopback, where the relay runs). Then:

```bash
export JAVA_HOME=<a JDK 17> ANDROID_HOME=<the Android SDK> NDK_HOME=<the SDK>/ndk/<version>
npm run tauri android build -- --apk --debug --target aarch64
adb install -r src-tauri/gen/android/app/build/outputs/apk/universal/debug/app-universal-debug.apk
```

A debug build is signed with the SDK's own debug key, so it installs on any phone with installing
from this computer allowed (USB debugging on, or copy the APK to the phone and open it). A release
build for others needs a signing key of its own (`docs/PLAN-mobile.md`, stage 7).

## Tests

- `cargo test` in `src-tauri/`: the relay, the share inbox, and the address and version checks.
- `node tests/mobileapp.test.mjs` (from the repository root): the app's own screens.
- `node tests/share.test.mjs`: the sheet that asks where a share goes.
- `python -m pytest tests/test_mobile.py`: what the computer's pages may ask of the app, versions, licences.
