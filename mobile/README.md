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
from this computer allowed (USB debugging on, or copy the APK to the phone and open it).

### The release key and updates (`docs/PLAN-mobile.md`, stage 7)

Every release carries `Project-Athena_<version>_android.apk`, signed with the project's own key, and a
phone updates from Settings, About. Android installs an update only when it is signed with the same key as
the app on the phone, so the key is made once and never changes. Make it, keep a copy outside the
repository (a lost key means every phone removes the app and installs it again):

```bash
keytool -genkeypair -v -keystore project-athena-release.jks -alias project-athena -keyalg RSA -keysize 4096 -validity 36500
base64 -i project-athena-release.jks | pbcopy
```

Then add the repository secrets `ANDROID_KEYSTORE` (the base64 just copied), `ANDROID_KEYSTORE_PASSWORD`,
`ANDROID_KEY_ALIAS` (`project-athena`) and `ANDROID_KEY_PASSWORD`. Without them a release has no Android app.
To sign a release build on this computer instead, put the same four in
`src-tauri/gen/android/keystore.properties` (`storeFile`, `storePassword`, `keyAlias`, `keyPassword`; Git
ignores the file and `*.jks`).

A phone with a debug build has to remove it once and install the release APK from the release page; from
then on the button updates it.

### iPhone: TestFlight

Once, in the Apple Developer site, under Certificates, IDs & Profiles, Identifiers: register the App IDs
`app.athenalite.mobile` and `app.athenalite.mobile.share` (the Share extension), both with **App Groups** on
and the group `group.app.athenalite.mobile` chosen. Without the second one the build cannot sign the extension.

Then in App Store Connect (a paid Apple Developer account):

1. **Apps, +, New App**: iOS, any name not taken on the App Store, bundle ID `app.athenalite.mobile` (it is
   listed once Xcode has signed the app for an iPhone), any SKU.
2. **Users and Access, Integrations, App Store Connect API, Team Keys**: generate a key with **Admin** access
   (it lets the build make its own distribution certificate and profiles). Download the `.p8` (Apple gives it
   only once) and note the key ID and the issuer ID.
3. Add the repository secrets `APPLE_TEAM_ID`, `ASC_KEY_ID`, `ASC_ISSUER_ID` and `ASC_KEY_P8` (the `.p8` file's text).

Each release then builds the iPhone app and sends it to TestFlight, with the release's run number as its
build number (the Share extension gets the same one). After Apple has processed it, add yourself to an
internal testing group in the app's TestFlight tab and install it with the TestFlight app. The app's
Settings, About then points to TestFlight when a newer version is out.

## Tests

- `cargo test` in `src-tauri/`: the relay, the share inbox, the update's checksum, and the address and version checks.
- `node tests/mobileapp.test.mjs` (from the repository root): the app's own screens.
- `node tests/share.test.mjs`: the sheet that asks where a share goes.
- `node tests/phoneupdate.test.mjs`: updating the app from Settings, About.
- `python -m pytest tests/test_mobile.py`: what the computer's pages may ask of the app, versions, licences.
