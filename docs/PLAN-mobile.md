# Project Athena on a phone: a new phone layout, then a phone app

Status: design approved 4 Dec 2026 (all recommendations, plus the five tweaks below). Mockups:
`docs/mockups/mobile.html` (open it in a browser; every phone works). Stages 1 and 2 shipped in 0.8.0, stage 3 in 0.8.1 and stages 4 and 5 (the phone app) in 0.9.0 and stage 6 (sharing) in 0.9.1 (4 Dec). Stage 7 (builds, release and updating the app with one button, and the keyboard fix) is built, not yet released.

The phone layout from 0.7.0 works, but it is the desktop squeezed: the model menu runs off the screen, the chat box
holds five controls in one row, and the bottom bar has five tabs. This plan redoes the phone layout around one chat
box and a drawer, in the desktop's own look, and then wraps it in an app for iPhone and Android that reaches the
computer over Tailscale or Headscale, as the browser does today.

## Choices

1. **The app: Tauri 2 mobile, with the phone layout inside the app.** The same Tauri as the desktop app. The app
   ships its own copy of `static/`, opens at once on its own screens, and talks to the computer over the API with a
   key it keeps in the Keychain (iOS) or Keystore (Android). Not chosen: an app that only shows the computer's page
   (a blank screen whenever Tailscale is off, and it still feels like a website); Swift and Kotlin apps (three
   frontends to keep in step).
2. **Navigation: a drawer and three tabs.** The drawer has Notes, Vault, Apps and the chats, with New chat, search
   and Settings at the bottom. The tab bar has Chat, Notes and Apps. A chat hides the tab bar so the answer gets the
   room.
3. **Notifications: only while the app is open, in the first version.** Push on iOS needs a relay server holding an
   Apple key, which is a service of ours that sees when something happens. Decided later, on its own.
4. **Home: your own recent work.** Up to three cards (a chat, an agent or workflow run that finished, an app) and no
   suggestions.
5. **Shipping: Android first, iOS when the Apple account is ready.** The Android app is an APK on the GitHub release.
   The iOS app needs a paid Apple developer account, for TestFlight as well as the App Store; until then the
   browser's Add to Home Screen stays the iPhone's way in.

## The look

The approved tweaks to the first mockups:

1. **Where an app fits** shows as two icons, a monitor and a phone. Green fits; a yellow phone means it may work on a
   phone but is not checked; no icon means the app is not made for that screen. An app made for a phone only shows
   only the phone, green.
2. **The connection dot** in the drawer and in Settings: green when connected, yellow while reconnecting or when the
   connection drops in and out, red when the computer cannot be reached.
3. **The drawer** covers the whole screen over the page, blurred. New chat, search and Settings are icons with no
   words, the same size and in the same spot as the tabs.
4. **The tabs** are three icons with no words, floating over the page; the highlight sits behind the current one.
5. **Motion**: the tab highlight slides to the tab picked, screens rise in, rows follow one after another, the drawer's
   blur and rows come in and go out, sheets slide down when they close, segmented controls slide their highlight, the
   send and mic buttons swap with a small pop, and a step at work shimmers. Nothing moves when the phone asks for
   reduced motion.

These two signals (fit and connection) are the only colors in the app's own frame: `--ok`, `--warn` and `--bad`, from
the content colors green, amber and red.

The desktop's design language, laid out for a thumb:

- the theme tokens from `athena.css`, light and dark; no new colors for the app itself apart from the status colors
  above (the mockup also adds `--bubble`, `--group` and `--veil`, three neutrals);
- the serif for screen titles and the greeting, the mark, the icon set and its stroke weight;
- hairlines and no shadows; sheets and the drawer sit above a dimmed page;
- 44 px touch targets, 16 px text in fields, the notch and the home bar kept clear;
- round 44 px buttons at the top, a pill-shaped chat box, bottom sheets with a grabber;
- the same words for things as the desktop.

## Part 1 (0.8.0 and 0.8.1): the new phone layout, in the browser

Built in the existing phone layout (`static/js/phone/`, `static/css/phone.css`), so it reaches every phone that opens
Project Athena today. The desktop layout does not change.

### Stage 1: the shell

- A bottom sheet component: grabber, drag down to close, the scrim closes it, Escape and the back gesture close it,
  focus stays inside while it is open.
- The drawer: from the menu button and a swipe from the left edge, over the page blurred. The connection line with
  its dot (from the live stream: open is green, reconnecting is yellow, still not back after 20 seconds is red).
  Chat, Notes, Vault, Apps; the chats newest first, grouped Today, Yesterday, This week, Older; a running chat shows a
  dot. New chat, Search (a sheet that searches every chat) and Settings as three icons where the tabs are.
- The top bar: menu, the model and the computer it runs on, new chat. Until stage 2 the model opens today's model
  menu, as a sheet from the bottom.
- The tabs: Chat, Notes and Apps as floating icons, the highlight sliding to the one picked. Shown on Home, Notes and
  Apps; a chat, the Vault and Settings have none.
- Settings on a phone starts small: this phone's name, Sign out, and Full version (until today in More). Stage 3
  fills it in.
- Chat (`#/chat`) is Home now; the chat list moves into the drawer and `phone/chats.js` goes.
- Home: the mark, a greeting by the time of day, "What can I help with?", the recent work cards, the chat box.
  `GET /api/recent` returns the three cards (latest chat, latest finished run, latest changed app).

### Stage 2: chat

- The chat box: **+**, the text, then the mic (the keyboard's own dictation) or send, and stop while it answers.
  Sits above the keyboard (`visualViewport`).
- The + sheet: Camera, Photos, Files; From the Vault; Search the web; Changes (Ask first or Auto); Reasoning (the
  levels the model has).
- The model sheet: search, grouped by where the model runs, what each model can do, the current one checked.
  What a model can do shows only what is known for sure: its size when the name says it (27B), and "thinks"
  when it takes a reasoning setting. Reading images is learned only when a model refuses one, so it is not shown.
  A group of more than 8 models shows as one row that opens it.
- Messages: yours in a bubble, answers full width. Thinking and each tool step fold into one line that opens.
  Copy, Ask again, and More (Save as note, Share) under an answer. Ask again is under the last answer only, and
  Share only where the phone's browser can share.
- The mic does not record: no browser dictation keeps the voice on the device, so it brings up the keyboard,
  whose own mic dictates.

### Stage 3: Notes, Apps, Vault, Settings

- Notes: serif title, pinned first, two-line snippets; the editor full screen.
- Apps: two cards a row with the fit icons. `apppage.phone_check` gains a third answer: "fits", "maybe" (only small
  problems, such as a hover that reveals something, or the page was never checked) and "no" (a fixed width or fixed
  grid columns wider than a phone). Each app also says whether it fits a computer: "no" only for a page written for a
  phone (a `max-width` under 600 px on the main element); `fitsPhone` becomes `fits: {computer, phone}`, and the old
  field stays for older pages.
- Vault: folders and files, + to add a photo, a picture from the camera or a file into the folder you are in.
  The folder you are in is the open file's folder, or else the folder last opened in the list.
- Settings on a phone: this device, Connection, Default model, Search the web, Appearance, Full version, About,
  Sign out this phone. Settings only the computer may change are not shown. The default model is shown with
  "Set on the computer": choosing it goes through /api/setup, which only the computer may write. Appearance is
  kept on the phone and leaves the computer's look alone.

## Part 2 (0.9.0): the phone app

### Stage 4: what the computer needs (built)

- **A key for the app.** Sign-in today puts the device key in an HttpOnly cookie (`pa_device`). The app signs in
  with the same six-digit code and gets the key in the answer instead (`POST /api/devices/signin` with
  `"client": "app"`, no cookie set). It sends it as `Authorization: Bearer`. `core/middleware.py` (`device_key`)
  accepts either. Signing out or removing the device on the computer ends both.
- **No requests across origins.** The plan was to answer the app's own origins (`tauri://localhost`,
  `http://tauri.localhost`). The relay below made that unneeded: every request reaches the computer from the app
  itself, so the computer still answers no other origin.
- **One scan to connect.** While remote access is on, Add a device shows a QR code with the address and the code
  (`projectathena://connect?url=...&code=...`, `src/remote.py` `connect_link`). The phone's camera opens the app,
  which connects and signs in. The address and the code alone stay for a browser.
- **Versions.** `GET /api/version` (open without a key) says the computer's version and the oldest app it works
  with (`core/config.py` `MIN_APP`). The app says "Update Project Athena on the computer" or "Update this app"
  before anything breaks.

### Stage 5: the app (built; checked in the iPhone simulator and the Android emulator)

**Decision: the app shows the computer's own pages through a relay on the phone.** Copying `static/` into the app
was the plan. It would make the phone layout one version behind the computer after every update, and every
link, picture, the live stream and the apps' frames would need rewriting for another origin. Instead:

- The app bundles only its own screens (`mobile/ui/`): Connect, Sign in, Can't reach, An update is needed, Locked.
- After sign-in, `mobile/src-tauri/src/relay.rs` starts a small web server on the phone's loopback
  (`127.0.0.1`, a port picked at start). It passes every request on to the computer with the key as
  `Authorization: Bearer`, and the window opens the computer's pages through it. The phone layout always matches
  the computer's version.
- Only the app's window may use it: the window opens `/__athena/start?t=<secret>` once, made fresh at each start,
  which sets an HttpOnly cookie (`SameSite=Lax`, since the app itself opens that first page). A request without
  it gets 403. The page's cookies, `Authorization`, `Origin`, `Host` and `Sec-Fetch-*` stay on the phone; the
  computer's `Set-Cookie` stays off it. The key never reaches the page.
- When the computer answers 401, or the page signs this phone out, the relay forgets the key, answers every
  later request as signed out (so the page's own reload cannot land on the web sign-in) and the app shows Sign
  in with the reason. A page load that cannot reach the computer shows Can't reach, which tries again every 10
  seconds and when the network comes back.
- Requests to the computer leave from Rust, not the web view, so iOS's App Transport Security does not apply to
  them: an `http://` Headscale address works with no exception. `Info.ios.plist` allows only local networking
  (for the loopback relay). This settles the first risk below.
- The key: the Keychain on iPhone (`keyring`), a private file of the app on Android (`store.rs`).
- The app's own screens may call every command; the computer's pages (capabilities `workspace*.json`, remote
  `http://127.0.0.1:*`) may only send notifications, tap the haptic engine, ask for Face ID and read or change
  the app lock. `tests/test_mobile.py` guards this.
- On the computer's pages (`static/js/native.js`, nothing in a browser): a light tap on send; notifications,
  asked for on the first send and shown when an answer finishes while the app is in the background; App lock in
  Settings, This phone (Face ID, Touch ID or a fingerprint, with the passcode as fallback), off by default.
- A new chat on a phone no longer opens the keyboard by itself, and sheets stay below the status bar and above
  the keyboard (`static/css/phone.css`).
- A QR code link is kept in the app until its own screens ask for it (`pending_link`), so a link that opens the
  app before its window is ready (Android) is not lost. On Android, plain http is allowed only to `127.0.0.1`
  (`gen/android/.../network_security_config.xml`), for the relay.
- Camera and Photos come through the file picker, which both systems already offer (usage strings in
  `Info.ios.plist`).

### Stage 6: share to Project Athena (built; checked in the iPhone simulator and the Android emulator)

- The phone keeps each share in an inbox folder until the person picks where it goes: one folder per share
  (`<milliseconds>-<random>/`), the files as `<n>.<ext>`, then `share.json` (`{text, files: [{name, type, file}]}`)
  written last, so a folder without it is still being written. At most 10 files a share; shares left for a day
  are removed.
- iOS: a Share extension (`gen/apple/ShareExtension`, target `ShareExtension`, id `app.athenalite.mobile.share`)
  copies into the App Group `group.app.athenalite.mobile`, which the app reads too, and opens the app with
  `projectathena://share`. It takes text, one web link, and up to 10 photos, videos or files. If it cannot open
  the app it says "Saved. Open Project Athena to choose where it goes."
- Android: SEND and SEND_MULTIPLE (`*/*`) on MainActivity. `ShareInbox.kt` copies into the app's cache and sends
  itself `projectathena://share`.
- No plugin was needed: `src/share.rs` reads the inbox; the page asks with `pending_share` and says it is done
  with `finish_share` (both allowed to the computer's pages, nothing more). The page reads the files from the relay
  (`/__athena/share/<id>/<n>`), so nothing leaves the phone before a choice.
- The app wakes the page with an `athena:share` event when the link comes in; the page also looks on load and
  whenever the app comes back to the front.
- The sheet (`static/js/phone/share.js`) shows what came (photos as tiles, files by name and size, the text), then
  Start a new chat, Add to a chat (recent chats, not app chats) or Save in the Vault (pick a folder).
- Decision: no message field in the sheet. The two chat choices put the files and the text in the chat box,
  not sent, where the person can add a question; Save in the Vault saves the text as a note,
  "Shared YYYY-MM-DD HH.MM.md". Closing the sheet puts the share aside and the phone removes it.
- Xcode: `project.yml` holds the extension; after changing it, regenerate with `xcodegen generate` while
  `gen/apple/Externals` is empty (otherwise the Rust libraries are added as resources), then restore the app's
  `Info.plist`, which xcodegen rewrites without the keys Tauri adds.

### Stage 7: builds, release and updating the app (built; the update checked in the Android emulator, the keyboard on both)

Goal: from the first release of this stage on, a new phone app never needs a cable, Xcode or Android Studio.
On Android an update is one button and the system's Install; on iPhone TestFlight updates the app by itself.
Most changes need no app update at all (the app shows the computer's own pages); this is for the app's own part:
the relay, the Share extension, permissions, icons.

**The Android APK in every release**

- The release workflow builds a release APK (`tauri android build --apk`, universal, so phones and emulators
  both take it), signed with one key kept as repository secrets (`ANDROID_KEYSTORE` base64,
  `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`). It is added to the release as
  `Project-Athena_<version>_android.apk` and to `SHA256SUMS.txt`.
- John makes the key once (the command goes in `mobile/README.md`) and keeps a copy outside the repository: a lost
  key means every phone has to remove the app and install it again.
- Android only installs an update signed with the same key as the app on the phone. So the debug builds on phones
  now (signed with the SDK's debug key) are removed once, by hand, and the first release APK is installed from
  the release page. From then on, updates come through the button.
- `versionCode` comes from the version (Tauri: major x 1,000,000 + minor x 1,000 + patch), so it always grows.

**The update button on Android**

- The computer learns the newest app version from GitHub's latest release, the request `check_release` already
  makes (same guard, log and daily switch, listed in Settings, Privacy). A Git install, which checks commits,
  makes that one request as well when a phone is signed in. Newer means the release's tag is newer than the
  app's version and the release lists `Project-Athena_<version>_android.apk`.
- `/api/session` gains `app: {version, android}` (`android` true when the APK is there). The phone's Settings,
  About shows "Update the app to 0.9.x" under the version when the app is older.
- Tapping it: the computer downloads the APK from the release (the address is made here from the tag, never taken
  from GitHub's answer, as `check_release` does now), checks it against the release's `SHA256SUMS.txt`, keeps it
  in the data folder (one copy, removed when a newer one comes) and serves it to signed-in phones only, at
  `/api/devices/app.apk`. The phone only ever talks to the computer.
- In the app a new command, `update_app` (allowed to the computer's pages: it takes no arguments), reads
  `/api/devices/app.apk` from the computer with the app's key (src/update.rs), into the app's own cache, checks
  the size and the SHA-256 the computer sends with it (`X-Athena-Sha256`), and hands it to Android's installer
  (InstallPlugin.kt: `ACTION_VIEW` through the app's FileProvider, only for a file in its own cache). Android
  shows its own "Do you want to update this app?". The first time, Android first opens "Install unknown apps" for
  Project Athena (`REQUEST_INSTALL_PACKAGES`); the page then says "Allow Project Athena to install apps, then tap
  Update again."
- Android checks the APK's signature against the installed app, so even a computer that served a wrong file could
  not install anything but our signed app.
- The row says "Getting it from the computer...", then "Android asks you to install it." (no progress bar: the
  app's own APK is small). After the install the app starts again, and the relay and sign-in come back by
  themselves.

**iPhone: TestFlight**

- iOS never lets an app install itself, so the button there is TestFlight, which updates the app by itself like
  the App Store. Internal testing (up to 100 people on the team) needs no review from Apple.
- John's part, once: create the app in App Store Connect (`app.athenalite.mobile`, with the Share extension and the
  App Group already registered by the signing run), make an App Store Connect API key (Admin, so the
  run can make the distribution certificate and profiles itself), and add the
  secrets `APPLE_TEAM_ID`, `ASC_KEY_ID`, `ASC_ISSUER_ID`, `ASC_KEY_P8`. Then install TestFlight on the iPhone
  and accept the invitation. Never in the repository: the team ID and the key.
- The release workflow, on the macOS runner, builds a signed archive with automatic signing through the API key
  (`tauri ios build --export-method app-store-connect`, with `APPLE_API_KEY`, `APPLE_API_ISSUER` and
  `APPLE_API_KEY_PATH`) and uploads it with `xcrun altool`. `--build-number` is the workflow's run number, so a
  re-run never collides with an upload already made. `ITSAppUsesNonExemptEncryption` is false (only
  standard HTTPS), so each build skips the export question.
- Until the secrets exist the job is skipped, not failed, so releases go on.
- The phone's Settings, About on an iPhone shows "Update the app to 0.9.x, Install it from TestFlight" when the
  computer knows a newer app version and this app came from TestFlight (its receipt is a sandbox receipt); it
  opens TestFlight (`itms-beta://`). An app installed from Xcode shows only its version. TestFlight's automatic
  updates are on by default.
- The App Store later needs a demo computer or a video for the reviewer; not in this stage.

**The keyboard (a fix that came with this stage)**

- iPhone: the web view put its form bar (up, down and a check mark) above the keyboard, and the page never saw
  the keyboard (the app's `innerHeight` shrinks with it), so it kept room for the tabs and the home bar. The bar is
  removed (src/keyboard.rs: the web view's content view gets a subclass whose `inputAccessoryView` is nil), and
  the page sees the keyboard by the tallest visible height at this width (static/js/phone/shell.js). With the
  keyboard up the tabs go and the chat box sits on the keyboard.
- Android: edge to edge, Android no longer made the page shorter for the keyboard, so the chat box was under it.
  MainActivity pads the page by the keyboard's height.

**Tests**

- pytest: the app version in `/api/session`; the APK address made from the tag; a wrong checksum refused and
  nothing served; `/api/devices/app.apk` only for signed-in phones; the Git install makes one release request
  only when a phone is signed in; the workflow signs the APK from secrets and skips TestFlight without them.
- jsdom: About shows the button only when the app is older; Android's steps and the one-line notice; the iPhone
  TestFlight row; nothing in a browser.
- cargo: the checksum's form and the SHA-256 used to compare it.
- By hand: the emulator updates 0.9.x to the next version with the button; the iPhone takes a TestFlight build.

## Risks and checks

- **Headscale has no HTTPS certificates**, so those users connect to `http://` and a 100.x address. Settled by the
  relay (stage 5): the app's requests leave from Rust, which App Transport Security does not cover, so no
  exception is declared.
- **Tauri mobile is younger than Tauri desktop.** Stage 5 starts with a bare app on a real iPhone and Android phone
  before anything else is built on it.
- **The app and the computer drift apart.** The version check above, and the API only grows: new fields are added,
  old ones kept.
- **The keyboard.** iOS and Android WebViews move the page differently when the keyboard opens. Tested on both.

## Tests

- jsdom (`tests/phone.test.mjs` and new suites): the drawer, the sheets, Home and its cards, the chat box states,
  the + and model sheets, the tab bar, and Settings on a phone.
- pytest: `/api/recent`, the app key and Bearer sign-in, the two app origins and nothing else, the version
  check, the QR link.
- `cargo test` for the share inbox (`src/share.rs`). A checklist for the real devices: Connect by QR, by address, the
  lock, share from Photos, Tailscale off and on.
